import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import httpx2 as httpx

from gateway import Access
from projection import rebuild
from tests.sample import example


class Service(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app, self.sign = example(tmp.name)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )
        self.addAsyncCleanup(self.client.aclose)

    def identity(self, **params):
        return {"Cf-Access-Jwt-Assertion": self.sign(**params)}

    async def test_legacy_links_need_a_verified_account(self):
        self.app.redirects["/older"] = b"/sample/sample_rows"
        self.assertEqual((await self.client.get("/older")).status_code, 403)
        r = await self.client.get("/older", headers=self.identity())
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["location"], "/sample/sample_rows")
        for value in ["//example.invalid", "/a\r\nX: value", "https://example.invalid", "/../x"]:
            with self.assertRaises(ValueError):
                Access(
                    None,
                    issuer="https://sample.cloudflareaccess.com",
                    audience="sample",
                    account="owner@example.invalid",
                    redirects={"/older": value},
                )

    async def test_access_denied(self):
        for path in [
            "/",
            "/.json",
            "/sample",
            "/sample/sample_rows.json",
            "/-/plugins",
            "/-/auth-token",
        ]:
            r = await self.client.get(
                path, headers={"X-Verified-Viewer": "true", "Authorization": "Bearer invalid"}
            )
            self.assertEqual(r.status_code, 403)
        for kwargs in [
            {"email": "other@example.invalid"},
            {"aud": "another"},
            {"iss": "https://other.invalid"},
            {"exp": 1},
        ]:
            self.assertEqual(
                (await self.client.get("/", headers=self.identity(**kwargs))).status_code, 403
            )
        self.assertEqual(
            (
                await self.client.get("/", headers={"cookie": "CF_Authorization=invalid"})
            ).status_code,
            403,
        )

    async def test_api(self):
        headers = self.identity()
        for path in [
            "/",
            "/.json",
            "/sample",
            "/sample/sample_rows.json",
            "/sample/sample_view.json",
        ]:
            response = await self.client.get(path, headers=headers)
            self.assertEqual(response.status_code, 200, path)
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertNotIn("private_state", response.text)
        self.assertEqual(
            (await self.client.get("/sample/private_state", headers=headers)).status_code, 404
        )
        self.assertNotEqual((await self.client.get("/sample.db", headers=headers)).status_code, 200)
        value = await self.client.get(
            "/sample/sample_rows.json?_shape=array",
            headers={"cookie": "CF_Authorization=" + self.sign()},
        )
        self.assertEqual(value.json(), [{"id": 1, "title": "Oak"}])

    async def test_table_links_without_optional_catalogue(self):
        response = await self.client.get("/sample/sample_rows", headers=self.identity())
        self.assertIn('href="/sample/sample_rows?title__exact=Oak"', response.text)
        self.assertIn('href="/sample/sample_rows/1"', response.text)
        self.assertIn('data-row-action="edit"', response.text)
        self.assertIn('data-row-action="delete"', response.text)

    async def test_charts_and_agent_require_access(self):
        headers = self.identity()
        charts = "/sample/sample_rows/-/charts/suggest.json"
        for path in (charts, "/-/agent"):
            self.assertEqual((await self.client.get(path)).status_code, 403)
        suggestions = await self.client.get(charts, headers=headers)
        self.assertTrue(suggestions.json()["ok"])
        self.assertEqual((await self.client.get("/-/agent", headers=headers)).status_code, 200)
        background = await self.client.get("/-/agent/background", headers=headers)
        self.assertEqual(background.status_code, 403)

    async def test_map_scripts_and_tiles_respect_access_and_referrer_policy(self):
        with closing(sqlite3.connect(self.root / "sample.db")) as db:
            db.executescript("""
                create table places(name text, latitude real, longitude real);
                insert into places values('Oak', 52.3, 4.9);
            """)
        headers = self.identity()
        page = "/sample/places"
        self.assertEqual((await self.client.get(page)).status_code, 403)
        response = await self.client.get(page, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["referrer-policy"], "same-origin")
        self.assertIn('TILE_REFERRER_POLICY: "same-origin"', response.text)
        for column in ("latitude", "longitude"):
            self.assertIn(f'MAP_{column.upper()}_COLUMN = "{column}"', response.text)
        for asset in (
            "datasette-cluster-map/datasette-cluster-map.js",
            "datasette-cluster-map/leaflet.markercluster.min.js",
            "datasette-cluster-map/leaflet.markercluster.css",
            "datasette-leaflet/leaflet-v1.9.4.js",
            "datasette-leaflet/leaflet-v1.9.4.css",
        ):
            url = "/-/static-plugins/" + asset
            self.assertIn(url, response.text)
            self.assertEqual((await self.client.get(url)).status_code, 403)
            resource = await self.client.get(url, headers=headers)
            self.assertEqual(resource.status_code, 200)
            self.assertIn("no-store", resource.headers["cache-control"])

    async def test_edit_source(self):
        headers = {**self.identity(), "Content-Type": "application/json"}
        r = await self.client.post(
            "/sample/sample_rows/-/insert", headers=headers, json={"row": {"title": "Pine"}}
        )
        self.assertIn(r.status_code, (200, 201), r.text[:250])
        with closing(sqlite3.connect(self.root / "origin.db")) as db:
            self.assertEqual(db.execute("select count(*) from sample_rows").fetchone()[0], 2)
        r = await self.client.post(
            "/sample/private_state/-/insert", headers=headers, json={"row": {"preference": "Red"}}
        )
        self.assertNotIn(r.status_code, (200, 201))
        rebuild(self.root / "origin.db", self.root / "sample.db", ["sample_rows"], ["sample_view"])
        self.assertIn(
            "Pine", (await self.client.get("/sample/sample_rows.json", headers=headers)).text
        )

    async def test_failed_refresh_preserves_existing(self):
        with self.assertRaises((KeyError, ValueError)):
            rebuild(self.root / "origin.db", self.root / "sample.db", ["missing"])
        with closing(sqlite3.connect(self.root / "sample.db")) as db:
            self.assertEqual(db.execute("select * from sample_view").fetchall(), [("Oak",)])
        with self.assertRaises(ValueError):
            rebuild(self.root / "origin.db", self.root / "origin.db", ["sample_rows"])

    def test_strict_issuer(self):
        for bad in [
            "http://example.invalid",
            "https://sample.cloudflareaccess.com@invalid",
            "https://sample.cloudflareaccess.com/path",
        ]:
            with self.assertRaises(ValueError):
                Access(None, issuer=bad, audience="sample", account="owner@example.invalid")
