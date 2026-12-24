import asyncio
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx2 as httpx

from plugins.timeline import CONCURRENCY, LIMIT, boundaries, collect, compile_source
from tests.sample import example


class TimelineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "sample.db"
        app, sign = example(tmp.name, browsing=True)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Cf-Access-Jwt-Assertion": sign()},
        )
        self.addAsyncCleanup(self.client.aclose)

    async def test_html_and_api(self):
        home = await self.client.get("/")
        self.assertIn('href="/-/timeline"', home.text)
        page = await self.client.get("/-/timeline?day=2026-07-02")
        self.assertEqual(page.status_code, 200)
        self.assertIn("2/7/26 00:04", page.text)
        response = await self.client.get("/-/timeline.json?day=2026-07-02&source=sample")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["events"][0]["start"], "2026-07-01T22:04:59Z")
        self.assertIsNone(body["events"][0]["end"])
        self.assertIsNone(body["next"])
        self.assertFalse(body["partial"])
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertNotIn("private_state", response.text)
        self.assertNotIn("rowid", response.text)
        self.assertEqual(
            (await self.client.get("/-/timeline.json?day=2026-07-01")).json()["total"], 0
        )

    async def test_guards(self):
        path = "/-/timeline.json"
        for suffix in (
            "?sql=select+1",
            "?day=2025-02-29",
            "?day=2026-01-01&day=2025-01-01",
            "?page=-1",
            "?page=100000000",
        ):
            self.assertEqual((await self.client.get(path + suffix)).status_code, 400)
        for name in ("other", "sample%27", "_internal", "private_state"):
            self.assertEqual((await self.client.get(path + "?source=" + name)).status_code, 404)
        for endpoint in ("/-/timeline", "/-/timeline.json"):
            self.assertEqual(
                (
                    await self.client.get(endpoint, headers={"Cf-Access-Jwt-Assertion": "invalid"})
                ).status_code,
                403,
            )
        self.assertNotEqual((await self.client.post(path)).status_code, 200)
        with self.assertRaises(ValueError):
            compile_source("sample", {"table": "not;sql", "start": "time"}, {})

    async def test_pagination_across_identical_times(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.executemany(
                "insert into records(recorded_at) values(?)", [("2026-07-01T22:04:59Z",)] * LIMIT
            )
            db.commit()
        first = (await self.client.get("/-/timeline.json?day=2026-07-02")).json()
        self.assertEqual(len(first["events"]), LIMIT)
        self.assertTrue(first["next"].startswith("/-/timeline.json?"))
        last = (await self.client.get(first["next"])).json()
        self.assertEqual(len(last["events"]), 1)
        self.assertIsNone(last["next"])

    def test_calendar_boundaries(self):
        zone = ZoneInfo("Europe/Paris")
        for day, hours in ((date(2026, 3, 29), 23), (date(2026, 10, 25), 25)):
            a, b = map(datetime.fromisoformat, boundaries(day, zone))
            self.assertEqual((b - a).total_seconds(), hours * 3600)
        self.assertEqual(boundaries(date(2024, 2, 29), zone, True), ("2024-02-29", "2024-03-01"))

    async def test_one_hundred_independent_databases(self):
        class Adapter:
            live = peak = 0

            def __init__(self, index):
                self.db = sqlite3.connect(":memory:")
                self.db.execute("create table events(t text, label text, seconds real)")
                self.db.execute("create index ix on events(t)")
                self.db.execute(
                    "insert into events values(?, 'Sample', 12)",
                    (f"2026-06-02T09:{index % 60:02}:00Z",),
                )

            async def execute(self, sql, params, **kwargs):
                Adapter.live += 1
                Adapter.peak = max(Adapter.peak, Adapter.live)
                try:
                    await asyncio.sleep(0)
                    return SimpleNamespace(rows=self.db.execute(sql, params).fetchall())
                finally:
                    Adapter.live -= 1

        dbs = {f"sample_{i}": Adapter(i) for i in range(100)}
        for obj in dbs.values():
            self.addCleanup(obj.db.close)
        env = SimpleNamespace(
            timeline_slots=asyncio.Semaphore(CONCURRENCY),
            get_database=dbs.__getitem__,
            browser_zone=ZoneInfo("Europe/Paris"),
        )
        feeds = [
            compile_source(
                name, {"table": "events", "start": "t", "kind": "label", "seconds": "seconds"}, {}
            )
            for name in dbs
        ]
        day = date(2026, 6, 2)
        offsets = dict.fromkeys(dbs, 0)
        start = time.perf_counter()
        stats, events, more = await collect(env, feeds, day, offsets)
        print(
            f"100 synthetic databases in {time.perf_counter() - start:.3f}s, peak reads {Adapter.peak}"
        )
        self.assertLessEqual(Adapter.peak, 3)
        self.assertEqual(len(events), 100)
        self.assertEqual(sum(r["count"] for r in stats), 100)
        self.assertEqual(events[0]["when"], "2/6/26 11:59")
        self.assertIsNone(more)
        dbs["sample_2"].db.execute("drop table events")
        stats, events, _ = await collect(env, feeds, day, offsets)
        self.assertEqual(len(events), 99)
        self.assertIsNone(stats[2]["count"])
