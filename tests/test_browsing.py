"""Presentation tests use only disposable SQLite files and a test identity."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx2 as httpx

from plugins.browsing import as_date
from tests.sample import example


class Dates(unittest.TestCase):
    def test_calendar_and_epoch(self):
        zone = ZoneInfo("Europe/Paris")

        def show(value, column="field"):
            date = as_date(value, column, zone, [])
            return date.strftime("%Y-%m-%d %H:%M") if date else None

        self.assertEqual(show("2026-07-01T22:04:59.234Z"), "2026-07-02 00:04")
        self.assertEqual(show("2026-01-02T03:04:05+01:00"), "2026-01-02 03:04")
        self.assertEqual(show("2026-01-02 03:04:05", "start_utc"), "2026-01-02 04:04")
        self.assertEqual(show("2026-01-02"), "2026-01-02 00:00")
        self.assertEqual(show(1704067200, "start_epoch"), "2024-01-01 01:00")
        self.assertEqual(show(1704067200000, "timestamp_ms"), "2024-01-01 01:00")
        self.assertEqual(show(1704067200000000000, "mtime_ns"), "2024-01-01 01:00")
        for value in (None, "2024-02-31", "see 2025-12-01", 1704067200, "23:12", "ok"):
            self.assertIsNone(show(value, "id"))


class Browsing(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "sample.db"
        app, sign = example(tmp.name, browsing=True)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Cf-Access-Jwt-Assertion": sign()},
        )
        self.addAsyncCleanup(self.client.aclose)

    async def test_navigation(self):
        for path in ["/", "/sample"]:
            page = await self.client.get(path)
            self.assertEqual(page.status_code, 200)
            self.assertIn('href="/sample/recent"', page.text)
            self.assertIn("Recent entries", page.text)
            self.assertIn("Entries", page.text)
            self.assertNotIn('href="/sample/maintenance"', page.text)
            self.assertNotIn('href="/sample/sqlite_sequence"', page.text)
            self.assertNotIn('href="/sample/empty_table"', page.text)
            self.assertNotIn('href="/sample/sample_view"', page.text)
        full = await self.client.get("/sample?_show_hidden=1")
        self.assertIn('href="/sample/empty_table"', full.text)
        self.assertIn('href="/sample/sample_view"', full.text)
        self.assertEqual((await self.client.get("/sample/maintenance")).status_code, 200)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("insert into empty_table values(1)")
            db.commit()
        self.assertIn('href="/sample/empty_table"', (await self.client.get("/sample")).text)
        self.assertIn('href="/sample/empty_table"', (await self.client.get("/")).text)

    async def test_date_display_keeps_sources_intact(self):
        for path in ["/sample/records", "/sample/records/1", "/sample/recent"]:
            response = await self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn("2/7/26 00:04", response.text)
        facet = await self.client.get("/sample/records?_facet=recorded_at")
        self.assertEqual(facet.status_code, 200)
        self.assertGreaterEqual(facet.text.count("2/7/26 00:04"), 2)
        original = "2026-07-01T22:04:59Z"
        for path in [
            "/sample/records.json?_shape=array",
            "/sample/records.csv",
            "/sample/recent.json",
        ]:
            self.assertIn(original, (await self.client.get(path)).text)
        self.assertEqual(
            (
                await self.client.get(
                    "/sample/recent", headers={"Cf-Access-Jwt-Assertion": "invalid"}
                )
            ).status_code,
            403,
        )
