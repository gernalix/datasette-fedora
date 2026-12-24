"""Publish a small time-only projection without copying a source database."""

import math
import os
import sqlite3
import stat
import tempfile
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True)
class Shape:
    """Dates or UTC instants, plus explicitly permitted optional columns."""

    intervals: bool = False
    seconds: bool = False
    dates: bool = False
    kinds: tuple[str, ...] = ()

    def columns(self):
        if self.dates and (self.intervals or self.seconds):
            raise ValueError("Calendar dates do not carry intervals")
        if self.seconds and not self.intervals:
            raise ValueError("Durations need two endpoints")
        names = ["event_date" if self.dates else "started_utc"]
        if self.intervals:
            names.append("ended_utc")
        if self.seconds:
            names.append("seconds")
        if self.kinds:
            names.append("event_type")
        return names

    def row(self, start, end=None, kind=None):
        # Never pass free text through, even on a parse error.
        if self.dates:
            if type(start) is not date:
                raise ValueError("Expected a date")
            result = [start.isoformat()]
        else:
            result = [stamp(start)]
        if end is not None and (not self.intervals or type(end) is not int or end < start):
            raise ValueError("Invalid endpoint")
        if self.intervals:
            result.append(stamp(end) if end is not None else None)
        if self.seconds:
            result.append((end - start) / 1_000_000 if end is not None else None)
        if self.kinds:
            if not isinstance(kind, str) or kind not in self.kinds:
                raise ValueError("Unapproved event type")
            result.append(kind)
        elif kind is not None:
            raise ValueError("Event type is not enabled")
        return tuple(result)


def stamp(microseconds):
    if type(microseconds) is not int:
        raise ValueError("Expected integer microseconds")
    moment = EPOCH + timedelta(microseconds=microseconds)
    return moment.isoformat(timespec="microseconds").replace("+00:00", "Z")


def columns_of(conn):
    schema = conn.execute(
        "select type, name from sqlite_schema where type != 'index' order by name"
    ).fetchall()
    if schema != [("table", "events")]:
        raise ValueError("Unexpected projection objects")
    return [r[1] for r in conn.execute("pragma table_xinfo(events)")]


def _private(path, mode):
    st = path.lstat()
    if (
        path.resolve() != path
        or st.st_uid != os.getuid()
        or stat.S_IMODE(st.st_mode) != mode
        or (mode == 0o600 and (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1))
        or (mode == 0o700 and not stat.S_ISDIR(st.st_mode))
    ):
        raise ValueError("Unsafe projection path")


def publish(destination, shape, records, *, expected, budget=15):
    """Validate before replacing. Preserve the inode used by open Datasette readers."""
    destination = Path(destination).absolute()
    _private(destination.parent, 0o700)
    if not math.isfinite(budget) or not 0 < budget <= 120 or expected < 0:
        raise ValueError("Invalid build limits")
    deadline = time.monotonic() + budget

    def check_time(*_):
        if time.monotonic() >= deadline:
            raise TimeoutError("Projection budget reached")

    def rows():
        for i, record in enumerate(records):
            if not i % 1024:
                check_time()
            yield shape.row(*record)

    columns = shape.columns()
    types = {
        "started_utc": "text not null",
        "event_date": "text not null",
        "ended_utc": "text",
        "event_type": "text not null",
        "seconds": "real",
    }
    spec = ", ".join(f"{key} {types[key]}" for key in columns)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        stage = Path(tmp) / "prepared"
        stage.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(stage)) as src:
            src.execute("pragma temp_store=memory")
            src.execute("pragma trusted_schema=off")
            src.execute(f"create table events ({spec}) strict")
            placeholders = ",".join("?" for _ in columns)
            with src:
                src.executemany(f"insert into events values ({placeholders})", rows())
                src.execute(f"create index events_time on events ({columns[0]})")
            if (
                columns_of(src) != columns
                or src.execute("select count(*) from events").fetchone()[0] != expected
            ):
                raise ValueError("Incomplete projection")
            if src.execute("pragma quick_check").fetchall() != [("ok",)]:
                raise ValueError("Projection integrity failure")
            check_time()
            if destination.is_symlink() or destination.exists():
                _private(destination, 0o600)
                with closing(
                    sqlite3.connect(destination.as_uri() + "?mode=rw", uri=True, timeout=1)
                ) as dst:
                    dst.execute("pragma trusted_schema=off")
                    if columns_of(dst) != columns:
                        raise ValueError("Destination schema differs")
                    src.backup(dst, pages=256, progress=check_time, sleep=0.05)
            else:
                # Atomic create without clobbering a different writer's file.
                os.link(stage, destination)
    _private(destination, 0o600)
    return expected
