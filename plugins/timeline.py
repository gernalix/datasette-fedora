"""Merge a bounded day of indexed, viewer-authorized events without ATTACH."""

import asyncio
import math
import re
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import urlencode

from datasette import hookimpl
from datasette.database import QueryInterrupted
from datasette.resources import TableResource
from datasette.utils.asgi import Response

LIMIT = 120
TIMEOUT_MS = 600
CONCURRENCY = 3


def boundaries(day, zone, dates=False):
    tomorrow = day + timedelta(days=1)
    if dates:
        return day.isoformat(), tomorrow.isoformat()
    # Midnight on adjacent civil days may be 23 or 25 hours apart.
    return tuple(
        datetime.combine(d, time.min, tzinfo=zone)
        .astimezone(timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%S")
        for d in (day, tomorrow)
    )


def identify(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", value):
        raise ValueError("Invalid timeline field")
    return '"' + value + '"'


def compile_source(name, entry, menu):
    # All identifiers and labels come from the deployment profile.
    # No web parameter is treated as a column, filename, expression or permission.
    table = entry["table"]
    start = identify(entry["start"])
    fields = [start] + [
        identify(entry[key]) if entry.get(key) else "null" for key in ("end", "seconds", "kind")
    ]
    base = f" from {identify(table)} where {start} >= ? and {start} < ?"
    return {
        "name": name,
        "title": menu.get("title", name),
        "note": entry.get("note", ""),
        "table": table,
        "dates": bool(entry.get("dates")),
        "count": "select count(*)" + base,
        "rows": "select "
        + ", ".join(fields)
        + base
        + f" order by {start} desc, rowid desc limit ? offset ?",
    }


def instant(value, zone, dates=False):
    if dates:
        return datetime.combine(date.fromisoformat(value), time.min, tzinfo=zone)
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def display(dt, zone):
    local = dt.astimezone(zone)
    return f"{local.day}/{local.month}/{local:%y %H:%M}"


def event(source, row, zone):
    raw, end_raw, seconds, kind = row
    start = instant(raw, zone, source["dates"])
    end = instant(end_raw, zone) if end_raw is not None else None
    if seconds is not None and (not math.isfinite(seconds) or seconds < 0):
        raise ValueError("Invalid duration")
    if end is None and seconds is not None and not source["dates"]:
        end = start + timedelta(seconds=seconds)
    if end is not None and end < start:
        raise ValueError("Invalid interval")
    return {
        "source": source["name"],
        "title": source["title"],
        "start": raw,
        "end": end_raw if end_raw is not None else (end.isoformat() if end else None),
        "when": display(start, zone),
        "until": display(end, zone) if end else None,
        "kind": kind,
        "seconds": seconds,
        "date_only": source["dates"],
        "_order": start.astimezone(timezone.utc),
    }


async def scan(ds, source, day, offset):
    db = ds.get_database(source["name"])
    args = boundaries(day, ds.browser_zone, source["dates"])

    async def query(sql, params):
        return (
            await db.execute(sql, params, custom_time_limit=TIMEOUT_MS, log_sql_errors=False)
        ).rows

    async with ds.timeline_slots:
        count = (await query(source["count"], args))[0][0]
        if count <= offset:
            return count, []
        rows = await query(source["rows"], (*args, LIMIT, offset))
        return count, [event(source, r, ds.browser_zone) for r in rows]


async def collect(ds, sources, day, offsets):
    async def one(s):
        try:
            return await scan(ds, s, day, offsets[s["name"]])
        except (
            sqlite3.Error,
            QueryInterrupted,
            TimeoutError,
            TypeError,
            OverflowError,
            ValueError,
        ):
            return None, []

    # Knowing partial results is more useful than silently counting a failed read as zero.
    work = [asyncio.create_task(one(s)) for s in sources]
    try:
        if work:
            await asyncio.wait(work, timeout=5)
        results = [t.result() if t.done() and not t.cancelled() else (None, []) for t in work]
    finally:
        for task in work:
            if not task.done():
                task.cancel()
        await asyncio.gather(*work, return_exceptions=True)
    stats = []
    all_rows = []
    for source, (count, rows) in zip(sources, results, strict=True):
        stats.append({k: source[k] for k in ("name", "title", "note")} | {"count": count})
        all_rows.extend(rows)
    # Stable ties preserve source and row order; no original record identifiers are emitted.
    all_rows.sort(key=lambda r: r["_order"], reverse=True)
    visible = all_rows[:LIMIT]
    next_offsets = offsets.copy()
    for row in visible:
        del row["_order"]
        next_offsets[row["source"]] += 1
    more = bool(visible) and any(
        s["count"] is not None and next_offsets[s["name"]] < s["count"] for s in stats
    )
    return stats, visible, next_offsets if more else None


def parse_offsets(raw, sources):
    if not raw:
        return {s["name"]: 0 for s in sources}
    parts = raw.split(",")
    if len(parts) != len(sources) or any(not re.fullmatch("[0-9]{1,8}", p) for p in parts):
        raise ValueError("Invalid page")
    return {s["name"]: int(v) for s, v in zip(sources, parts, strict=True)}


async def timeline(datasette, request):
    ds = datasette
    if request.method not in {"GET", "HEAD"}:
        return Response.text("Read only", status=405, headers={"Allow": "GET, HEAD"})
    if not request.actor or request.actor.get("id") != "viewer":
        return Response.text("Access denied", status=403)
    args = request.args
    today = datetime.now(ds.browser_zone).date()
    chosen = args.get("source", "")
    authorized = []
    for source in ds.timeline_feeds:
        if await ds.allowed(
            actor=request.actor,
            action="view-table",
            resource=TableResource(database=source["name"], table=source["table"]),
        ):
            authorized.append(source)
    sources = [s for s in authorized if not chosen or s["name"] == chosen]
    if not sources:
        return Response.text("Source unavailable", status=404)
    try:
        if any(k not in {"day", "source", "page"} or len(args.getlist(k)) != 1 for k in args):
            raise ValueError
        raw = args.get("day", today.isoformat())
        day = date.fromisoformat(raw)
        if day.isoformat() != raw or not 1 < day.year < 9999:
            raise ValueError
        offsets = parse_offsets(args.get("page", ""), sources)
    except ValueError:
        return Response.text(
            "Use one calendar date in YYYY-MM-DD format and a valid page.", status=400
        )
    stats, rows, following = await collect(ds, sources, day, offsets)

    def link(d=day, source=chosen, offset=None, api=False):
        params = {"day": d.isoformat()}
        if source:
            params["source"] = source
        if offset:
            params["page"] = ",".join(str(v) for v in offset.values())
        return str(ds.urls.path("/-/timeline" + (".json" if api else ""))) + "?" + urlencode(params)

    api = request.path.endswith(".json")
    result = {
        "day": day.isoformat(),
        "timezone": str(ds.browser_zone),
        "sources": stats,
        "partial": any(s["count"] is None for s in stats),
        "total": sum(s["count"] or 0 for s in stats),
        "events": rows,
        "next": link(offset=following, api=api) if following else None,
    }
    if api:
        return Response.json(result)
    return Response.html(
        await ds.render_template(
            "timeline.html",
            {
                **result,
                "choices": [(s["name"], s["title"]) for s in authorized],
                "selected": chosen,
                "previous_day": link(day - timedelta(days=1)),
                "next_day": link(day + timedelta(days=1)),
                "today": link(today),
                "daily": link(),
                "all_sources": link(source=""),
                "json_page": link(offset=offsets if args.get("page") else None, api=True),
                "page_start": sum(offsets.values()) + 1,
                "paged": bool(args.get("page")),
            },
            request=request,
            view_name="timeline",
        )
    )


@hookimpl
def register_routes(datasette):
    options = getattr(datasette, "browser_settings", {})
    feeds = options.get("timeline", {})
    if not feeds:
        return []
    datasette.timeline_slots = asyncio.Semaphore(CONCURRENCY)
    datasette.timeline_feeds = [
        compile_source(name, entry, options["databases"][name])
        for name, entry in sorted(feeds.items())
    ]
    return [(r"^/-/timeline(?:\.json)?$", timeline)]
