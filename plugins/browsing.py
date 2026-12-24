"""Presentation-only catalogue and date formatting for the authenticated viewer."""

import re
import sqlite3
from datetime import datetime, timezone

from datasette import hookimpl
from markupsafe import Markup

ISO = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[ Tt]\d\d:\d\d(?::\d\d(?:[.,]\d+)?)?(?:[zZ]|[+-]\d\d:?\d\d)?)?"
)
EPOCH = re.compile(r"(?:^|_)(?:epoch|timestamp|mtime|unix_time)(?:_(?:ns|us|ms|s))?$", re.I)


def as_date(value, column, zone, naive_utc):
    """Only parse entire ISO values or numeric fields with an explicit time name."""
    if value is None or zone is None or not isinstance(value, (str, int, float)):
        return None
    col = (column or "").casefold()
    raw = str(value).strip()
    if not raw or len(raw) > 48:
        return None
    try:
        if ISO.fullmatch(raw):
            date = datetime.fromisoformat(raw.replace("z", "+00:00").replace("Z", "+00:00"))
            if len(raw) == 10:
                return date
            if date.tzinfo is None:
                if col.endswith("_utc") or col in naive_utc:
                    date = date.replace(tzinfo=timezone.utc)
                else:
                    return date
        elif EPOCH.search(col) and re.fullmatch(r"-?\d{1,19}(?:\.\d+)?", raw):
            unit = col.rsplit("_", 1)[-1]
            digits = len(raw.lstrip("-").split(".", 1)[0])
            scale = {"s": 1, "ms": 1000, "us": 10**6, "ns": 10**9}.get(unit)
            if not scale:
                scale = 10 ** (3 * max(0, (digits - 8) // 3))
            date = datetime.fromtimestamp(float(raw) / scale, tz=timezone.utc)
        else:
            return None
        return date.astimezone(zone)
    except (ValueError, OverflowError, OSError):
        return None


def formatted(value, column, ds):
    date = as_date(
        value,
        column,
        getattr(ds, "browser_zone", None),
        getattr(ds, "browser_settings", {}).get("naive_utc", ()),
    )
    if date is not None:
        return f"{date.day}/{date.month}/{date:%y %H:%M}"
    return None


@hookimpl(tryfirst=True)
def render_cell(value, column, datasette):
    label = formatted(value, column, datasette)
    if label:
        # Keep the source value available without changing sort or edit semantics.
        return Markup(
            '<span class="display-date" style="white-space:nowrap;font-variant-numeric:tabular-nums" title="{}">{}</span>'
        ).format(str(value), label)


def populated(conn, names):
    # A single indexed or sequential first-row read per table, never count(*).
    keep = set()
    for name in names:
        quoted = '"' + name.replace('"', '""') + '"'
        try:
            if conn.execute(f"select 1 from {quoted} limit 1").fetchone():
                keep.add(name)
        except sqlite3.Error:
            # Unknown is not empty. Keep the table available for inspection.
            keep.add(name)
    return keep


class Catalogue:
    def __init__(self, ds, request):
        self.ds = ds
        self.request = request
        self.options = ds.browser_settings
        self.menus = self.options.get("databases", {})

    def title(self, db):
        return self.menus.get(db, {}).get("title", db)

    def label(self, db, table):
        return self.menus.get(db, {}).get("labels", {}).get(table, table)

    def column(self, db, name):
        return self.menus.get(db, {}).get("columns", {}).get(name, name)

    def facets(self, groups):
        result = []
        for group in groups:
            values = []
            for item in group["results"]:
                label = formatted(item["label"], group["name"], self.ds)
                values.append(dict(item, label=label) if label else item)
            result.append(dict(group, results=values))
        return result

    async def visible(self, name, table_names, view_names):
        db = self.ds.get_database(name)
        skip = set(self.menus.get(name, {}).get("hide", ()))
        names = set(table_names) - skip
        if names and self.options.get("hide_empty", True):
            names = await db.execute_fn(lambda conn: populated(conn, names))
        names.update(set(view_names) - skip)
        return sorted(names, key=lambda n: self.label(name, n).casefold())

    async def home(self, databases):
        # Use Datasette's permissions before generating any custom links.
        allowed = await self.ds.allowed_resources("view-table", self.request.actor)
        groups = {}
        async for record in allowed.all():
            groups.setdefault(record.parent, set()).add(record.child)
        cards = []
        for entry in databases:
            name = entry["name"]
            db = self.ds.get_database(name)
            names = groups.get(name, set()) - set(await db.hidden_table_names())
            views = names.intersection(await db.view_names())
            visible = await self.visible(name, names - views, views)
            page = await self.ds.list_queries(name, actor=self.request.actor, limit=50)
            cards.append(dict(name=name, visible=visible, shortcuts=page.queries))
        return sorted(cards, key=lambda card: self.title(card["name"]).casefold())


@hookimpl
def extra_template_vars(datasette, request):
    if getattr(datasette, "browser_settings", None) and request:
        return {"catalogue": Catalogue(datasette, request)}
