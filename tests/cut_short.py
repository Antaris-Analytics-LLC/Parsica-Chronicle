"""Cutting a start short, for tests/test_start_cut_short.py: every statement the start sends to the store (each
execute and each executescript, in order) is counted, and the start is cut short at one of them, before it runs. By an
error, CutShort raised in its place, or by the process killed there: SIGKILL where the platform has it, else the
nearest it has (TerminateProcess on Windows), so nothing in the process runs after it. The read-only connection of the
whole-catalog check, and any connection to another database, is left as it is. Kept apart from the test module so that
a process the test kills imports only this and the store.
"""

from __future__ import annotations

import os
import signal
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator
from unittest import mock

from parsica_chronicle import store as store_module

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)   # one clock for a start cut short and one never cut
KILL = getattr(signal, "SIGKILL", signal.SIGTERM)
NOT_REACHED = 3                                            # a killed start's process ends here if it was never cut
FULL = "database or disk is full"                          # SQLite's own words for SQLITE_FULL


class CutShort(Exception):
    """The test's own error, raised where it cuts the start short."""


class Counting(sqlite3.Connection):
    """A connection that counts what it is sent and cuts the start short at statement number Counting.at. A third way
    to cut, full, does in the statement's place what SQLite does when the disk is full: it rolls the whole transaction
    back by itself, then raises the error. Whether SQLite takes back the whole transaction or the statement alone
    after some other errors (an interrupt among them) depends on its internals, so the test does it exactly."""

    at: int | None = None
    how = "error"
    sent: list[str] = []

    def _send(self, sql: str) -> None:
        Counting.sent.append(sql)
        if len(Counting.sent) != Counting.at:
            return
        if Counting.how == "kill":
            os.kill(os.getpid(), KILL)
        if Counting.how == "full":
            super().execute("ROLLBACK")
            raise sqlite3.OperationalError(FULL)
        raise CutShort(sql)

    def execute(self, sql, *args):
        self._send(sql)
        return super().execute(sql, *args)

    def executescript(self, script):
        self._send(script)
        return super().executescript(script)


@contextmanager
def cutting(path, at: int | None = None, how: str = "error") -> Iterator[list[str]]:
    """Inside it, every connection opened to write the store at *path* counts; the list it gives is what the start
    sent, in order. With *at*, the start is cut short at that statement, by *how*: error, kill or full."""
    real = sqlite3.connect
    target = Path(path).resolve()

    def connect(database, *args, **kwargs):
        if kwargs.get("uri") or str(database) == ":memory:" or Path(database).resolve() != target:
            return real(database, *args, **kwargs)
        return real(database, *args, factory=Counting, **kwargs)

    Counting.at, Counting.how, Counting.sent = at, how, []
    try:
        with mock.patch.object(store_module.sqlite3, "connect", connect):
            yield Counting.sent
    finally:
        Counting.at, Counting.how = None, "error"


@contextmanager
def frozen() -> Iterator[None]:
    """The store's clock stopped at NOW, so what a start writes is the same whenever it runs."""
    with mock.patch.object(store_module, "utcnow", lambda: NOW):
        yield


if __name__ == "__main__":
    # A start killed at one statement: python cut_short.py STORE N. Ends with NOT_REACHED if it never got there.
    import sys
    with frozen(), cutting(sys.argv[1], int(sys.argv[2]), "kill"):
        store_module.Store(sys.argv[1])
    sys.exit(NOT_REACHED)
