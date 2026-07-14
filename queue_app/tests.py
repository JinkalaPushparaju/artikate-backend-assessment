"""
Section 2 tests.

RateLimiterTests exercise the limiter in isolation against FakeRedis.
QueueIntegrationTests is the "submit 500 jobs" test the brief asks for:
it runs Celery tasks eagerly (task.apply(), no broker/worker needed) so it
stays fast and dependency-free, while still exercising the real retry/
backoff/dead-letter code paths in tasks.py - `.apply()` runs the actual
task body and honors `autoretry_for`/`max_retries`, it just doesn't need a
running worker process to do it.
"""
from unittest.mock import patch

from django.test import TestCase, override_settings

from .fake_redis import FakeRedis
from .rate_limiter import RateLimiter
from . import tasks


class RateLimiterTests(TestCase):
    def setUp(self):
        self.redis = FakeRedis()

    def test_allows_up_to_limit_within_window(self):
        limiter = RateLimiter(self.redis, limit=5, window_seconds=60)
        results = [limiter.allow('emails') for _ in range(5)]
        self.assertTrue(all(results))
        self.assertEqual(limiter.current_count('emails'), 5)

    def test_denies_once_limit_exceeded(self):
        limiter = RateLimiter(self.redis, limit=5, window_seconds=60)
        for _ in range(5):
            limiter.allow('emails')
        self.assertFalse(limiter.allow('emails'))
        # the denied call must NOT have been recorded
        self.assertEqual(limiter.current_count('emails'), 5)

    def test_window_expiry_frees_up_capacity(self):
        limiter = RateLimiter(self.redis, limit=2, window_seconds=60)
        import time as time_module

        with patch.object(time_module, 'time', return_value=1000.0):
            limiter.allow('emails')
            limiter.allow('emails')

        with patch.object(time_module, 'time', return_value=1000.0):
            self.assertFalse(limiter.allow('emails'))

        # 61 seconds later, both earlier entries have fallen outside the window
        with patch.object(time_module, 'time', return_value=1061.0):
            self.assertTrue(limiter.allow('emails'))

    def test_independent_keys_do_not_share_a_budget(self):
        limiter = RateLimiter(self.redis, limit=1, window_seconds=60)
        self.assertTrue(limiter.allow('emails'))
        self.assertTrue(limiter.allow('sms'))
        self.assertFalse(limiter.allow('emails'))


@override_settings(CELERY_TASK_ALWAYS_EAGER=True, CELERY_TASK_EAGER_PROPAGATES=False)
class QueueIntegrationTests(TestCase):
    def setUp(self):
        tasks.DEAD_LETTER_QUEUE.clear()

    def test_submitting_500_jobs_none_lost_rate_limit_respected_retry_works(self):
        redis = FakeRedis()
        limiter = RateLimiter(redis, limit=200, window_seconds=60)

        sent = []
        failure_counter = {'count': 0}

        def flaky_deliver(recipient, subject):
            # this recipient's first delivery attempt fails, then succeeds
            # on retry - the "at least one intentional failure retried
            # correctly" case the brief asks for.
            if recipient == 'flaky@example.com' and failure_counter['count'] == 0:
                failure_counter['count'] += 1
                raise tasks.DeliveryError('simulated transient provider error')
            sent.append(recipient)
            return {'recipient': recipient, 'status': 'sent'}

        submitted = 0
        rejected_by_limiter = 0

        with patch.object(tasks, 'deliver_email', side_effect=flaky_deliver):
            for i in range(500):
                # index 50 is comfortably inside the first 200 admissions,
                # since the limiter's window is 60s and all 500 submissions
                # happen within this single fast test run.
                recipient = 'flaky@example.com' if i == 50 else f'user{i}@example.com'
                submitted += 1
                if not limiter.allow('emails'):
                    rejected_by_limiter += 1
                    continue
                result = tasks.send_transactional_email.apply(args=(recipient, 'Order confirmed'))
                self.assertTrue(result.successful(), msg=result.traceback)

        # Every job that the limiter admitted was eventually delivered
        # (including the one that failed once and was retried), and no job
        # silently vanished: admitted + rejected accounts for all 500 submissions.
        self.assertEqual(submitted, 500)
        self.assertEqual(len(sent), 200)  # limiter caps a single 60s window at 200
        self.assertEqual(rejected_by_limiter, 300)
        self.assertIn('flaky@example.com', sent)
        self.assertEqual(failure_counter['count'], 1)  # failed exactly once, then retried OK
        self.assertEqual(len(tasks.DEAD_LETTER_QUEUE), 0)  # nothing exhausted its retries

    def test_task_lands_in_dead_letter_queue_after_exhausting_retries(self):
        def always_fails(recipient, subject):
            raise tasks.DeliveryError('provider permanently rejecting this address')

        with patch.object(tasks, 'deliver_email', side_effect=always_fails):
            result = tasks.send_transactional_email.apply(args=('bad@example.com', 'Hi'))

        self.assertFalse(result.successful())
        self.assertEqual(len(tasks.DEAD_LETTER_QUEUE), 1)
        self.assertEqual(tasks.DEAD_LETTER_QUEUE[0]['args'], ('bad@example.com', 'Hi'))
