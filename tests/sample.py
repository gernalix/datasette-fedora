"""Synthetic fixtures with a fresh, process-local RSA key."""

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from projection import rebuild
from service import application


def example(directory, *, browsing=False):
    path = Path(directory)
    source = path / "origin.db"
    copy = path / "sample.db"
    with closing(sqlite3.connect(source)) as db:
        db.executescript("""
        create table sample_rows(id integer primary key, title text);
        create table private_state(id integer primary key, preference text);
        insert into sample_rows values(1,'Oak');
        insert into private_state values(1,'Blue');
        create view sample_view as select title from sample_rows;
        """)
    os.chmod(source, 0o600)
    rebuild(source, copy, ["sample_rows"], ["sample_view"])
    catalogue = {}
    if browsing:
        with closing(sqlite3.connect(copy)) as db:
            db.executescript("""
            create table empty_table(id integer primary key);
            create table maintenance(id integer primary key autoincrement);
            insert into maintenance values(1);
            create table records(id integer primary key, recorded_at text);
            insert into records values(1, '2026-07-01T22:04:59Z');
            create table items(
                id integer primary key, title text, started_utc text, tags text, note text, n integer
            );
            insert into items values
                (1, 'Oak & Pine', '2026-07-01T22:04:59Z', '["art","caffè","R&D"]', 'Walk #art #summer', 0),
                (2, 'Oak & Pine', '2026-07-02 21:59:59', 'artwork, caffè', 'See #artwork', 0),
                (3, 'Cedar', '2026-07-02T03:04:05+02:00', 'craft; art | sale', 'With #art.', 7),
                (4, 'Pine', '2026-07-02T22:00:00Z', '#art #craft', '', null),
                (5, 'Oak & Pine', '2026-07-01T21:59:59Z', 'art', null, 2);
            """)
        catalogue = {
            "timezone": "Europe/Paris",
            "timeline": {"sample": {"table": "records", "start": "recorded_at"}},
            "databases": {
                "sample": {
                    "title": "Notebook",
                    "hide": ["maintenance", "sample_view"],
                    "labels": {"records": "Entries"},
                    "columns": {"recorded_at": "Recorded"},
                    "queries": {
                        "recent": {
                            "title": "Recent entries",
                            "sql": "select recorded_at from records order by recorded_at desc limit 10",
                        }
                    },
                }
            },
        }
    access = {
        "issuer": "https://sample.cloudflareaccess.com",
        "audience": "synthetic-audience",
        "account": "viewer@example.invalid",
    }
    app = application(
        {
            "access": access,
            "browsing": catalogue,
            "https": False,
            "databases": {
                "sample": {
                    "file": str(copy),
                    "source": str(source),
                    "tables": ["sample_rows"],
                    "editable": ["sample_rows"],
                }
            },
        }
    )
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    app.keys = Mock()
    app.keys.get_signing_key_from_jwt.return_value.key = key.public_key()

    def signed(**overrides):
        now = int(time.time())
        fields = dict(
            iss=access["issuer"],
            aud=access["audience"],
            iat=now,
            exp=now + 120,
            email=access["account"],
        )
        return jwt.encode({**fields, **overrides}, key, algorithm="RS256")

    return app, signed
