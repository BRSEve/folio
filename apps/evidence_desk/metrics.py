"""Request-local timings. Trace records contain counts and timings only."""

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from time import perf_counter
import json
import logging
import os


active = ContextVar("folio_metrics", default=None)
counter_lock = Lock()


def add(name, number=1):
    if (row := active.get()) is not None:
        with counter_lock:
            row[name] += number


@contextmanager
def measure(name):
    if active.get() is None:
        yield
        return
    start = perf_counter()
    try:
        yield
    finally:
        add(name + "_ms", (perf_counter() - start) * 1000)


@contextmanager
def trace(request_id):
    path = os.getenv("FOLIO_TRACE_FILE")
    if not path:
        yield None
        return
    row = Counter()
    token = active.set(row)
    try:
        with measure("server"):
            yield row
    finally:
        active.reset(token)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(dict(row, trace=request_id)) + "\n")
        except OSError:
            logging.getLogger(__name__).warning("Folio could not write request timings")
