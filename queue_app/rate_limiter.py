"""
Section 2 — Redis-backed sliding-window rate limiter.

Approach chosen: sliding-window log using a Redis sorted set per rate-limit
key. Each allowed call adds a member scored by the current timestamp; old
entries outside the window are evicted before counting. Chosen over:

  - Fixed window (INCR + EXPIRE): simplest, but allows up to 2x the limit
    in a burst straddling a window boundary (e.g. 200 emails at 0:59 and
    200 more at 1:01 -> 400 in ~2 seconds). Unacceptable given the brief's
    "2000 requests in 10 seconds" burst scenario.
  - Token bucket (DECR + TTL): smoother and cheaper (O(1) vs O(log N)), but
    harder to reason about exactly for "never exceed N in any rolling
    window" - which is precisely what this brief asks for. Sliding window
    log gives an exact, inspectable count of calls in the last N seconds.

Atomicity: the "evict expired -> count -> add if under limit" sequence
runs as a single Redis Lua script (EVAL), so it executes as one atomic
operation server-side. This is stronger than wrapping the same steps in a
MULTI/EXEC pipeline, because a pipeline only guarantees the *commands*
run atomically - it can't make a decision (add only if count < limit)
*between* two of its own commands. A Lua script can, because the whole
script - read, branch, write - runs as a single indivisible step with no
other client able to interleave. No time.sleep() anywhere: a caller that
is denied is expected to retry the task later (see tasks.py), not poll.

Failure mode: if Redis is unreachable, `allow()` lets the redis.RedisError
propagate rather than silently allowing or silently blocking. For a
transactional-email system this is a deliberate fail-closed choice: better
for Celery to retry the task later (network blip, broker restart) than to
blow through the provider's 200/min limit and get the account suspended.
An operator could choose fail-open instead by catching RedisError at the
call site and letting the task through uncounted - that's a one-line
change, but this brief's failure requirement leans toward not silently
overshooting a hard third-party limit, so fail-closed is the default here.
"""
import time
import uuid

# KEYS[1] = sorted set key
# ARGV[1] = current timestamp (float, as string)
# ARGV[2] = window start (now - window_seconds)
# ARGV[3] = limit
# ARGV[4] = window_seconds (used for key TTL housekeeping)
# ARGV[5] = unique member suffix (avoids collisions on same-timestamp calls)
_SLIDING_WINDOW_SCRIPT = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], 0, ARGV[2])
local current = redis.call('ZCARD', KEYS[1])
if current >= tonumber(ARGV[3]) then
    return 0
end
redis.call('ZADD', KEYS[1], ARGV[1], ARGV[1] .. ':' .. ARGV[5])
redis.call('EXPIRE', KEYS[1], ARGV[4])
return 1
"""


class RateLimiter:
    def __init__(self, redis_client, limit, window_seconds, key_prefix='ratelimit'):
        self.redis = redis_client
        self.limit = limit
        self.window_seconds = window_seconds
        self.key_prefix = key_prefix
        self._script = redis_client.register_script(_SLIDING_WINDOW_SCRIPT)

    def _key(self, name):
        return f'{self.key_prefix}:{name}'

    def allow(self, name='default'):
        """
        Atomically check-and-consume one slot in the window.
        Returns True if the call is allowed (and is now counted), False if
        the limit is currently exceeded (nothing is recorded in that case).
        """
        now = time.time()
        window_start = now - self.window_seconds
        result = self._script(
            keys=[self._key(name)],
            args=[now, window_start, self.limit, self.window_seconds, uuid.uuid4().hex],
        )
        return bool(int(result))

    def current_count(self, name='default'):
        key = self._key(name)
        now = time.time()
        self.redis.zremrangebyscore(key, 0, now - self.window_seconds)
        return self.redis.zcard(key)
