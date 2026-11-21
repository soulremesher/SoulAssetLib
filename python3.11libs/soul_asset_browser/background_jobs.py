"""Bounded, ordered completion for background work without a future per asset."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor


def run_ordered(jobs, process, cancelled, workers=4):
    """Yield (one-based index, exception) after each completed input job.

    At most twice the worker count is submitted. Completion stays in input order
    so callers can refresh a completed prefix. Running jobs must check cancellation.
    """
    workers = max(1, workers)
    iterator = iter(enumerate(jobs, 1))
    pending = deque()
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        while not cancelled():
            while len(pending) < 2 * workers and not cancelled():
                try:
                    index, job = next(iterator)
                except StopIteration:
                    break
                pending.append((index, pool.submit(process, job)))
            if not pending or cancelled():
                break
            index, future = pending.popleft()
            error = None
            try:
                future.result()
            except Exception as exc:
                error = exc
            if cancelled():
                break
            yield index, error
    finally:
        for _, future in pending:
            future.cancel()
        pool.shutdown(wait=True, cancel_futures=True)
