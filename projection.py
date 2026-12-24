"""Materialize only selected tables. Never attach a private catalog for reads."""

import argparse
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import yaml


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def verified_connection(path):
    if not path.is_file() or path.is_symlink():
        raise ValueError("Expected an ordinary SQLite file")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    db.execute("pragma query_only=on")
    db.execute("pragma trusted_schema=off")
    db.execute("pragma temp_store=memory")
    return db


def rebuild(src, dest, tables, views=()):
    """Transactionally replace a small read model, preserving open readers."""
    if not tables or dest.is_symlink() or src.resolve() == dest.resolve():
        raise ValueError("Distinct source and destination and explicit tables are required")
    with (
        closing(verified_connection(src)) as source,
        closing(sqlite3.connect(":memory:")) as staging,
    ):
        source.execute("begin")
        schema = source.execute(
            "select type, name, tbl_name, sql from sqlite_schema where sql is not null and name not like 'sqlite_%'"
        ).fetchall()
        ddl = {(kind, name): sql for kind, name, _, sql in schema}
        staging.execute("pragma trusted_schema=off")
        for table in sorted(set(tables)):
            sql = ddl["table", table]
            if "virtual table" in sql.lower():
                raise ValueError("Virtual tables are not supported")
            staging.execute(sql)
            cols = [row[1] for row in source.execute("pragma table_info(" + quote(table) + ")")]
            names = ",".join(map(quote, cols))
            values = ",".join("?" for _ in cols)
            records = source.execute(f"select {names} from {quote(table)}")
            staging.executemany(f"insert into {quote(table)} ({names}) values ({values})", records)
        for kind, name, table, sql in schema:
            if kind == "index" and table in tables:
                staging.execute(sql)
        for view in sorted(set(views)):
            staging.execute(ddl["view", view])
        for view in views:
            staging.execute(f"select * from {quote(view)} limit 0")
        staging.commit()
        source.rollback()
        if (
            staging.execute("pragma quick_check").fetchall() != [("ok",)]
            or staging.execute("pragma foreign_key_check").fetchone()
        ):
            raise ValueError("Invalid projection")
        with closing(sqlite3.connect(dest, timeout=10)) as target:
            os.chmod(dest, 0o600)
            deadline = time.monotonic() + 30

            def limit(*_):
                if time.monotonic() > deadline:
                    raise TimeoutError("Projection is busy")

            staging.backup(target, pages=256, progress=limit)


def refresh(profile):
    for name, item in profile["databases"].items():
        if "source" in item:
            rebuild(Path(item["source"]), Path(item["file"]), item["tables"], item.get("views", []))


if __name__ == "__main__":
    os.umask(0o077)
    args = argparse.ArgumentParser()
    args.add_argument("profile", type=Path)
    refresh(yaml.safe_load(args.parse_args().profile.read_text()))
