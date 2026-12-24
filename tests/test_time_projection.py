import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path

from time_projection import Shape, columns_of, publish, stamp


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "clock.db"

    def test_strict_whitelist_and_refresh(self):
        policy = Shape(intervals=True, seconds=True)
        publish(self.path, policy, [(0, 1000001), (10, None)], expected=2)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        inode = self.path.stat().st_ino
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(columns_of(db), ["started_utc", "ended_utc", "seconds"])
            self.assertEqual(
                db.execute("select * from events order by rowid").fetchall(),
                [(stamp(0), stamp(1000001), 1.000001), (stamp(10), None, None)],
            )
            publish(self.path, policy, [(5, 5)], expected=1)
            self.assertEqual(
                db.execute("select * from events").fetchall(), [(stamp(5), stamp(5), 0)]
            )
            self.assertEqual(self.path.stat().st_ino, inode)
            for rows in [[("not a time", None)], [(2, 1)], [(1, 2, "extra")], [(0, 1.0)], []]:
                with self.assertRaises(ValueError):
                    publish(self.path, policy, rows, expected=1)
                self.assertEqual(db.execute("select count(*) from events").fetchone()[0], 1)
            with self.assertRaises(ValueError):
                publish(self.path, Shape(), [(100,)], expected=1)

    def test_date_only_and_categories(self):
        policy = Shape(dates=True, kinds=("Arrival", "Departure"))
        with self.assertRaises(ValueError):
            policy.row(date(2024, 1, 1), None, "free text")
        with self.assertRaises(ValueError):
            policy.row("2024-01-01", None, "Arrival")
        publish(self.path, policy, [(date(2024, 2, 29), None, "Arrival")], expected=1)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(columns_of(db), ["event_date", "event_type"])
            self.assertEqual(
                db.execute("select * from events").fetchone(), ("2024-02-29", "Arrival")
            )
        self.assertNotIn(b"free text", self.path.read_bytes())

    def test_unsafe_targets_are_rejected(self):
        other = self.path.with_name("unrelated.db")
        other.write_bytes(b"keep")
        os.symlink(other, self.path)
        with self.assertRaises(ValueError):
            publish(self.path, Shape(), [(0,)], expected=1)
        self.assertEqual(other.read_bytes(), b"keep")
