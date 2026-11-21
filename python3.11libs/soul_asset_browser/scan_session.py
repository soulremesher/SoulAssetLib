"""Memoization bounded to one scan; rescans always observe fresh filesystem data."""
from contextvars import ContextVar
from functools import wraps
import json
import os

_session = ContextVar('soul_scan_session', default=None)


def scan_scope(function):
    @wraps(function)
    def run(*args, **kwargs):
        token = _session.set({})
        try:
            return function(*args, **kwargs)
        finally:
            _session.reset(token)
    return run


def scan_cached(function):
    @wraps(function)
    def run(*args):
        cache = _session.get()
        if cache is None:
            return function(*args)
        key = (function, args)
        if key not in cache:
            cache[key] = function(*args)
        return cache[key]
    return run


@scan_cached
def _read_json(path):
    with open(path, encoding='utf-8') as stream:
        return json.load(stream)


def read_json(path):
    return _read_json(os.path.normcase(os.path.abspath(path)))
