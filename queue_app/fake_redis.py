"""
Minimal in-memory Redis test double for Section 2.

This sandbox has no reachable Redis server (network egress is restricted
to package registries only), so the test suite can't talk to a real
instance. FakeRedis implements just the handful of sorted-set commands
`rate_limiter.py` uses, plus a `register_script()` that executes the exact
same evict/count/add-if-under-limit logic as the real Lua script in
`rate_limiter.py`, in Python, against the same in-memory store - so the
*behavioural contract* under test (atomic check-and-add, correct eviction)
is identical to what the real Lua script guarantees on a real server.

This is a test double, not a Redis reimplementation - it is not
thread-safe and isn't meant to be. Point RateLimiter at a real
`redis.Redis.from_url(...)` client in dev/prod; nothing in rate_limiter.py
is FakeRedis-specific.
"""
import time


class FakeRedis:
    def __init__(self):
        self._sorted_sets = {}  # key -> {member: score}
        self._expiry = {}       # key -> expires_at (unix time), informational only

    def zadd(self, key, mapping):
        self._sorted_sets.setdefault(key, {}).update(mapping)
        return len(mapping)

    def zremrangebyscore(self, key, min_score, max_score):
        s = self._sorted_sets.get(key, {})
        to_remove = [m for m, score in s.items() if min_score <= score <= max_score]
        for m in to_remove:
            del s[m]
        return len(to_remove)

    def zcard(self, key):
        return len(self._sorted_sets.get(key, {}))

    def expire(self, key, seconds):
        self._expiry[key] = time.time() + seconds
        return True

    def register_script(self, script_body):
        # We don't parse Lua - we execute the equivalent logic directly.
        # This mirrors exactly what _SLIDING_WINDOW_SCRIPT in rate_limiter.py does.
        redis_self = self

        def _runner(keys, args):
            key = keys[0]
            now, window_start, limit, window_seconds, suffix = args
            now = float(now)
            window_start = float(window_start)
            limit = int(limit)
            window_seconds = float(window_seconds)

            redis_self.zremrangebyscore(key, 0, window_start)
            current = redis_self.zcard(key)
            if current >= limit:
                return 0
            redis_self.zadd(key, {f'{now}:{suffix}': now})
            redis_self.expire(key, window_seconds)
            return 1

        return _runner
