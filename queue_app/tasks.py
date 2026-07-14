"""
Section 2 — Celery task definitions.

Retry/backoff: `autoretry_for` + `retry_backoff=True` gives exponential
backoff (1s, 2s, 4s, ... capped by retry_backoff_max) automatically on any
DeliveryError, without hand-rolled retry-counting logic in the task body.
`retry_jitter=True` avoids a thundering herd of simultaneous retries.
`max_retries=5`: after the 5th failed attempt, Celery calls `on_failure`,
which is where we push the job onto the dead-letter queue rather than
losing it silently.

acks_late=True (also set globally via settings.CELERY_TASK_ACKS_LATE, and
repeated here at the task level for clarity/portability): the broker only
marks the message consumed *after* the task function returns, not the
moment a worker picks it up. See ANSWERS.md for what this means on SIGKILL.

Note on `deliver_email`: it's a plain module-level function, not a
parameter passed into the task. Task arguments get serialized (JSON by
default) to cross the broker to a worker process, so a callable can't be
passed as an argument to a real, non-eager task - this is a common mistake
in Celery code. Tests instead monkeypatch this module-level function to
simulate a transient provider failure, which is a realistic stand-in for
swapping in a real provider SDK call here.
"""
from celery import shared_task, Task


class DeliveryError(Exception):
    """Raised when the (simulated) email provider rejects/fails a send."""


DEAD_LETTER_QUEUE = []  # in-memory stand-in for a Redis list / dedicated DB table


def deliver_email(recipient, subject):
    """Swap this out for a real provider SDK call (SES, SendGrid, etc.)."""
    return {'recipient': recipient, 'subject': subject, 'status': 'sent'}


class EmailTask(Task):
    def on_failure(self, exc, task_id, args, kwargs, einfo):
        DEAD_LETTER_QUEUE.append({
            'task_id': task_id,
            'args': args,
            'kwargs': kwargs,
            'error': str(exc),
        })


@shared_task(
    bind=True,
    base=EmailTask,
    acks_late=True,
    autoretry_for=(DeliveryError,),
    retry_backoff=True,
    retry_backoff_max=60,
    retry_jitter=True,
    max_retries=5,
)
def send_transactional_email(self, recipient, subject):
    return deliver_email(recipient, subject)
