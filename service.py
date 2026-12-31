"""Serve an explicit list of private SQLite databases on loopback."""

import argparse
import os
import re
import sqlite3
from importlib.metadata import version
from pathlib import Path
from zoneinfo import ZoneInfo

import uvicorn
import yaml
from datasette.app import Datasette
from datasette.database import Database

from gateway import Access


class Projection(Database):
    """Reads use the projection. Only approved row edits go to the producer."""

    def __init__(self, ds, path, source, editable):
        super().__init__(ds, path=path, is_mutable=True)
        self.source = Path(source)
        self.editable = frozenset(editable)

    def connect(self, write=False):
        if not write:
            return super().connect(write=False)
        if not self.source.is_file() or self.source.is_symlink():
            raise ValueError("Write source unavailable")
        conn = sqlite3.connect(
            self.source.resolve().as_uri() + "?mode=rw",
            uri=True,
            check_same_thread=False,
            isolation_level="IMMEDIATE",
        )
        conn.execute("pragma foreign_keys=on")

        def authorize(action, table, column, db, trigger):
            if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                if table not in self.editable or db != "main":
                    return sqlite3.SQLITE_DENY
            if action in (
                sqlite3.SQLITE_ATTACH,
                sqlite3.SQLITE_DETACH,
                sqlite3.SQLITE_DROP_TABLE,
                sqlite3.SQLITE_ALTER_TABLE,
                sqlite3.SQLITE_CREATE_TABLE,
            ):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn.set_authorizer(authorize)
        self._all_connections.append(conn)
        return conn


def application(profile):
    if version("datasette") != "1.0a49":
        raise RuntimeError("This release requires the pinned Datasette alpha")
    specs = profile["databases"]
    browsing = profile.get("browsing") or {}
    menus = browsing.get("databases", {})
    if not set(menus) <= set(specs):
        raise ValueError("Unknown database in browsing profile")
    if not set(browsing.get("timeline", {})) <= set(menus):
        raise ValueError("Unknown database in timeline")
    if not specs:
        raise ValueError("No databases configured")
    files = []
    policy = {}
    for name, spec in specs.items():
        path = Path(spec["file"])
        if (
            not re.fullmatch("[a-zA-Z0-9_-]+", name)
            or path.stem != name
            or not path.is_absolute()
            or path.is_symlink()
            or not path.is_file()
        ):
            raise ValueError("Invalid or missing database")
        if path.stat().st_mode & 0o077:
            raise ValueError("Database permissions too broad")
        files.append(str(path))
        editable = spec.get("editable", [])
        if "source" in spec and not set(editable) <= set(spec["tables"]):
            raise ValueError("Write access requires projection membership")
        policy[name] = {
            "tables": {
                t: {
                    "permissions": {
                        op: {"id": "viewer"} for op in ("insert-row", "update-row", "delete-row")
                    }
                }
                for t in editable
            }
        }
        shortcuts = menus.get(name, {}).get("queries", {})
        if shortcuts:
            policy[name]["queries"] = {}
            for slug, entry in shortcuts.items():
                if not re.fullmatch(r"[a-z][a-z0-9_-]*", slug) or not re.match(
                    r"(?i)^\s*(select|with)\b", entry["sql"]
                ):
                    raise ValueError("Invalid read-only shortcut")
                policy[name]["queries"][slug] = {
                    "title": entry["title"],
                    "description": entry.get("description", ""),
                    "sql": entry["sql"],
                    "hide_sql": True,
                    "is_trusted": False,
                    "write": False,
                }
    settings = {
        "allow_download": False,
        "default_allow_sql": True,
        "sql_time_limit_ms": 5000,
        "allow_csv_stream": False,
        "force_https_urls": profile.get("https", True),
    }
    config = {
        "allow": {"id": "viewer"},
        "permissions": {"datasette-agent": {"id": "viewer"}},
        # Keep the gateway's referrer policy on requests for external map tiles.
        "plugins": {"datasette-leaflet": {"tile_referrer_policy": "same-origin"}},
        "databases": policy,
        "settings": settings,
    }
    ds = Datasette(
        files=files,
        config=config,
        cache_headers=False,
        plugins_dir=str(Path(__file__).parent / "plugins"),
        template_dir=str(Path(__file__).parent / "templates"),
        metadata=profile.get("metadata") or {},
    )
    ds.browser_settings = browsing
    ds.browser_zone = ZoneInfo(browsing.get("timezone", "UTC")) if browsing else None
    for name, spec in specs.items():
        if "source" in spec and spec.get("editable"):
            ds.remove_database(name)
            ds.add_database(
                Projection(ds, spec["file"], spec["source"], spec["editable"]), name=name
            )
    return Access(ds.app(), redirects=profile.get("redirects"), **profile["access"])


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("profile", type=Path)
    parser.add_argument("--port", type=int, default=18002)
    args = parser.parse_args()
    if args.profile.is_symlink() or args.profile.stat().st_mode & 0o077:
        raise SystemExit("Use a private profile")
    app = application(yaml.safe_load(args.profile.read_text()))
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=args.port,
        proxy_headers=False,
        access_log=False,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
