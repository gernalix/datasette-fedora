"""Presentation tests use only disposable SQLite files and a test identity."""

import re
import sqlite3
import tempfile
import unittest
from contextlib import closing
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo

import httpx2 as httpx

from plugins.browsing import as_date
from tests.sample import example


def filter_links(page):
    return [
        unescape(link) for link in re.findall(r'<a class="cell-filter [^"]+" href="([^"]+)"', page)
    ]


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

    async def ids(self, **filters):
        response = await self.client.get(
            "/sample/items.json", params={"_shape": "array", **filters}
        )
        self.assertEqual(response.status_code, 200, response.text[:200])
        return [row["id"] for row in response.json()]

    async def test_click_from_second_page_keeps_context(self):
        first = await self.client.get("/sample/items?_size=1&_sort=id&_facet=n&_facet=title")
        next_page = re.search(r'class="page-position-next" href="([^"]+)"', first.text)
        page = await self.client.get(unescape(next_page[1]))
        self.assertIn('data-row="2"', page.text)
        self.assertNotIn('data-row="1"', page.text)
        link = next(link for link in filter_links(page.text) if "started_utc__day" in link)
        self.assertEqual(
            parse_qs(urlsplit(link).query),
            {
                "started_utc__day": ["2026-07-02"],
                "_size": ["1"],
                "_sort": ["id"],
                "_facet": ["n", "title"],
            },
        )
        day = await self.client.get(link)
        self.assertIn('data-row="1"', day.text)
        self.assertIn('value="day" selected', day.text)
        self.assertIn('class="filters-clear"', day.text)
        self.assertIn(link, filter_links(day.text))
        tag = next(link for link in filter_links(day.text) if "tags__tag=art" in link)
        tagged = await self.client.get(tag)
        self.assertIn('value="tag" selected', tagged.text)
        self.assertIn("started_utc__day=2026-07-02", tag)
        self.assertIn("title__exact=Oak+%26+Pine", " ".join(filter_links(tagged.text)))
        self.assertEqual(await self.ids(started_utc__day="2026-07-02"), [1, 2, 3])
        self.assertEqual(await self.ids(title__exact="Oak & Pine"), [1, 2, 5])
        self.assertEqual(await self.ids(n__exact=0), [1, 2])
        self.assertEqual(await self.ids(note__exact=""), [4])
        self.assertEqual(await self.ids(note__isnull=1), [5])
        self.assertEqual(
            await self.ids(
                title__exact="Oak & Pine", started_utc__day="2026-07-02", tags__tag="art"
            ),
            [1],
        )

    async def test_tag_boundaries_and_original_values(self):
        self.assertEqual(await self.ids(tags__tag="art"), [1, 3, 4, 5])
        self.assertEqual(await self.ids(tags__tag="artwork"), [2])
        self.assertEqual(await self.ids(tags__tag="caffè"), [1, 2])
        self.assertEqual(await self.ids(tags__tag="R&D"), [1])
        self.assertEqual(await self.ids(tags__tag=["art", "craft"]), [3, 4])
        self.assertEqual(await self.ids(note__tag="#art"), [1, 3])
        self.assertEqual(await self.ids(tags__tag="%"), [])
        self.assertEqual(await self.ids(tags__tag="' or 1=1 --"), [])
        page = await self.client.get("/sample/items")
        links = filter_links(page.text)
        self.assertIn("/sample/items?tags__tag=R%26D", links)
        self.assertIn("/sample/items?note__tag=%23art", links)
        self.assertIn("/sample/items?note__exact=", links)
        self.assertIn("/sample/items?note__isnull=1", links)
        self.assertIn("/sample/items?n__exact=0", links)
        export = await self.client.get("/sample/items.json?tags__tag=R%26D&_shape=array")
        self.assertEqual(export.json()[0]["tags"], '["art","caffè","R&D"]')
        self.assertNotIn("cell-filter", (await self.client.get("/sample/items/1")).text)
        self.assertNotIn("cell-filter", (await self.client.get("/sample/recent")).text)
        self.assertIn(
            "/sample/sample_view?title__exact=Oak",
            filter_links((await self.client.get("/sample/sample_view")).text),
        )

    async def test_dates_mixed_storage_and_dst(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                create table clocks(id integer primary key, timestamp_ms integer, local_time text);
                insert into clocks values
                  (1, unixepoch('2026-03-28 22:59:59')*1000, '2026-03-28T23:59'),
                  (2, unixepoch('2026-03-28 23:00:00')*1000, '2026-03-29'),
                  (3, unixepoch('2026-03-29 21:59:59')*1000, '2026-03-29 23:59:59'),
                  (4, unixepoch('2026-03-29 22:00:00')*1000, '2026-03-30'),
                  (5, null, 'invalid'),
                  (6, null, '  2026-03-29 18:00  '),
                  (7, null, '2026-03-27T23:59:59-23:59');
            """)
        for field in ("timestamp_ms", "local_time"):
            query = f"{field}__day=2026-03-29"
            self.assertIn(query, (await self.client.get("/sample/clocks")).text)
            result = await self.client.get(f"/sample/clocks.json?{query}&_shape=array")
            expected = [2, 3] if field == "timestamp_ms" else [2, 3, 6, 7]
            self.assertEqual([row["id"] for row in result.json()], expected)

    async def test_truncated_text_and_binary(self):
        prefix = "A" * 8000
        with closing(sqlite3.connect(self.path)) as db:
            db.executemany(
                "insert into items(id, note) values (?, ?)",
                [(6, prefix + "x"), (7, prefix + "y"), (8, b"file"), (9, "first\nsecond")],
            )
            db.commit()
        page = await self.client.get("/sample/items?id__gt=5")
        self.assertIn('class="blob-download"', page.text)
        links = [link for link in filter_links(page.text) if "note__same=" in link]
        self.assertEqual(len(links), 4)
        for expected, link in enumerate(links, 6):
            self.assertLess(len(link), 200)
            result = await self.client.get(link)
            self.assertEqual(re.findall(r'<tr data-row="(\d+)"', result.text), [str(expected)])

    async def test_tag_lists_and_quoted_column(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                create table labels(id integer primary key, "book tags" text, "an""event" text);
                insert into labels values
                  (1, '["two words", "a,b"]', '2026-03-01T23:15:00Z'),
                  (2, 'two words
                art', '2026-03-02'),
                  (3, '["invalid"', null),
                  (4, '["\\ud800"]', 'other');
            """)
        page = await self.client.get("/sample/labels")
        links = filter_links(page.text)
        self.assertIn("/sample/labels?book+tags__tag=a%2Cb", links)
        for key in ('an"event__day', "book tags__tag"):
            value = "2026-03-02" if key.endswith("day") else "two words"
            query = urlencode({key: value})
            self.assertIn("/sample/labels?" + query, links)
            data = await self.client.get("/sample/labels.json?_shape=array&" + query)
            self.assertEqual([row["id"] for row in data.json()], [1, 2])

    async def test_escaping_and_access(self):
        value = '<b>" & + #? %_</b>'
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("insert into items(id, title, tags) values(6, ?, ?)", (value, "a, <script>"))
            db.commit()
        page = await self.client.get("/sample/items")
        self.assertNotIn(value, page.text)
        self.assertIn(
            "/sample/items?" + urlencode({"title__exact": value}), filter_links(page.text)
        )
        self.assertIn("/sample/items?tags__tag=%3Cscript%3E", filter_links(page.text))
        self.assertEqual(await self.ids(tags__tag="<script>"), [6])
        for query in ("started_utc__day=2026-02-31", "no_such_column__tag=art"):
            self.assertEqual((await self.client.get("/sample/items?" + query)).status_code, 400)
        denied = await self.client.get(
            "/sample/items?tags__tag=art", headers={"Cf-Access-Jwt-Assertion": "invalid"}
        )
        self.assertEqual(denied.status_code, 403)
        fragment = await self.client.get("/sample/items/-/fragment?_row=1")
        self.assertIn("/sample/items?tags__tag=art", filter_links(fragment.text))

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
