"""Table links and their SQL predicates share the same day and tag parsing."""

import hashlib
import json
import re
from datetime import date, timezone

from datasette import hookimpl
from datasette.filters import FilterArguments, Filters
from datasette.utils import escape_sqlite
from datasette.utils.asgi import BadRequest
from markupsafe import Markup

from plugins.browsing import as_date

TAG_COLUMN = re.compile(
    r"(?:^|[_ -])(?:(?:hash)?tags?|labels|keywords|etichette)(?:[_ -]?(?:json|csv|list|names))?$",
    re.I,
)
HASHTAG = re.compile(r"(?<![\w/#])(#\w+(?:[-./]\w+)*)")
ICON = Markup('<span class="filter-icon" role="img" aria-label="{}"></span>')


def tag_parts(value, column):
    """Return (text, is_tag) parts. Only split ordinary lists in tag columns."""
    if not isinstance(value, str) or not value:
        return []
    if TAG_COLUMN.search(column):
        if value.lstrip().startswith("["):
            try:
                items = json.loads(value)
            except (ValueError, RecursionError):
                return []
            if not isinstance(items, list) or not all(isinstance(t, str) for t in items):
                return []
        else:
            items = re.split(r"[,;|\n\t]|\s+(?=#)", value)
        parts = []
        for item in items:
            item = item.strip()
            if not item.removeprefix("#"):
                continue
            if re.search(r"[\ud800-\udfff]", item):
                return []  # A lone surrogate from a JSON escape is not valid UTF-8.
            if parts:
                parts.append((" ", False))
            parts.append((item, True))
        return parts
    if "#" in value:
        pieces = HASHTAG.split(value)
        if len(pieces) > 1:
            return [(text, bool(i % 2)) for i, text in enumerate(pieces) if text]
    return []


def local_day(ds, value, column):
    parsed = as_date(
        value, column, ds.browser_zone or timezone.utc, ds.browser_settings.get("naive_utc", ())
    )
    return parsed.date().isoformat() if parsed else None


def has_tag(value, column, tag):
    return any(
        text.removeprefix("#") == tag.removeprefix("#")
        for text, is_tag in tag_parts(value, column)
        if is_tag
    )


def value_key(value):
    """Keep long text and binary data out of links and single-line form fields."""
    if isinstance(value, str):
        return "text-" + hashlib.sha256(value.encode()).hexdigest()
    if isinstance(value, bytes):
        return "blob-" + hashlib.sha256(value).hexdigest()


@hookimpl
def prepare_connection(conn, datasette):
    conn.create_function(
        "browse_day", 2, lambda value, col: local_day(datasette, value, col), deterministic=True
    )
    conn.create_function("browse_has_tag", 3, has_tag, deterministic=True)
    conn.create_function("browse_value_key", 1, value_key, deterministic=True)


class CellFilters(Filters):
    """Keep the operators selected when editing Datasette's filter form."""

    def lookups(self):
        yield from super().lookups()
        yield "day", "on day", False
        yield "tag", "has tag", False
        if any(op == "same" for _, op, _ in self.selections()):
            yield "same", "value hash", False


@hookimpl
async def filters_from_request(request, database, table, datasette):
    # Datasette retains custom lookups in selections, pagination and clear-filters
    # links. Only the SQL and its human description need to be provided here.
    clauses, params, descriptions = [], {}, []
    columns = None
    for key in request.args:
        column, sep, op = key.rpartition("__")
        if not sep or op not in ("day", "tag", "same"):
            continue
        if columns is None:
            columns = await datasette.get_database(database).table_columns(table)
        if column not in columns:
            raise BadRequest("Unknown filter column")
        field = escape_sqlite(column)
        for value in request.args.getlist(key):
            i = len(clauses)
            params[f"cell_val{i}"] = value
            if op == "same":
                clauses.append(f"browse_value_key({field}) = :cell_val{i}")
                descriptions.append(f"{column} matches the selected value")
                continue
            params[f"cell_col{i}"] = column
            if op == "day":
                try:
                    day = date.fromisoformat(value)
                    if day.isoformat() != value:
                        raise ValueError
                except ValueError:
                    raise BadRequest("Use YYYY-MM-DD for a day filter") from None
                # Avoid invoking Python for distant ISO dates. Two UTC offsets
                # can differ by nearly 48 hours. Leave epochs and padded values
                # to the same parser used for display.
                ordinal = day.toordinal()
                params[f"lo{i}"] = date.fromordinal(max(1, ordinal - 2)).isoformat()
                params[f"hi{i}"] = date.fromordinal(
                    min(date.max.toordinal(), ordinal + 2)
                ).isoformat()
                clauses.append(
                    f"(substr({field}, 5, 1) != '-' or substr({field}, 1, 10) between :lo{i} and :hi{i})"
                    f" and browse_day({field}, :cell_col{i}) = :cell_val{i}"
                )
                descriptions.append(f"{column} is on {value}")
            else:
                clauses.append(f"browse_has_tag({field}, :cell_col{i}, :cell_val{i})")
                descriptions.append(f'{column} has tag "{value}"')
    return FilterArguments(clauses, params, descriptions)


class CellLinks:
    def __init__(self, ds, request, database, table):
        self.ds = ds
        # A row refreshed after editing is served from /-/fragment. Its links
        # must still go to the full table and start on the first page.
        self.path = ds.urls.table(database, table) + "?" + request.query_string
        self.limit = ds.setting("truncate_cells_html")
        self.remove = ["_next"]
        if request.path.endswith("/-/fragment"):
            self.remove.extend(("_row", "_nocount", "_nofacet", "_nosuggest"))

    def link(self, column, op, value, label, title):
        pair = (f"{column}__{op}", value)
        url = self.ds.urls.modify(self.path, remove=[*self.remove, pair], add=[pair])
        return Markup('<a class="cell-filter filter-{}" href="{}" title="{}">{}</a>').format(
            op, url, title, label
        )

    def tagged(self, column, parts):
        labels = []
        remaining = self.limit
        for text, is_tag in parts:
            if self.limit and len(text) > remaining:
                labels.append(text[:remaining] + "…")
                break
            labels.append(
                self.link(column, "tag", text, text, "Filter by this tag") if is_tag else text
            )
            remaining -= len(text)
        return Markup("").join(labels)

    def display(self, cell):
        column, raw, label = cell["column"], cell["raw"], cell["value"]
        if cell.get("is_special_link_column"):
            return label
        if raw is None:
            return self.link(column, "isnull", "1", Markup("<em>NULL</em>"), "Filter by NULL")
        day = local_day(self.ds, raw, column)
        title = "Filter by this value"
        if day:
            op, value, title = "day", day, f"Filter by day {day}"
        elif isinstance(raw, bytes) or (
            isinstance(raw, str) and (len(raw.encode()) > 2048 or "\n" in raw or "\r" in raw)
        ):
            op, value = "same", value_key(raw)
        else:
            op, value = "exact", str(raw)
        # Keep row, foreign key, URL and plugin actions intact. Never nest links.
        if isinstance(label, Markup) and not (day and 'class="display-date"' in label):
            if raw != "" or cell["value_type"] == "pk":
                return label + self.link(column, op, value, ICON.format(title), title)
        if raw == "":
            label = Markup('<em>""</em>')
        parts = tag_parts(raw, column) if not day else []
        if parts:
            tags = self.tagged(column, parts)
            if len(parts) == 1 and (not self.limit or len(parts[0][0]) <= self.limit):
                return tags
            title = "Filter by the entire cell"
            return tags + self.link(column, op, value, ICON.format(title), title)
        return self.link(column, op, value, label, title)

    def rows(self, rows):
        # Only the presentation objects passed to the table partial are changed.
        for row in rows:
            for cell in row:
                cell["value"] = self.display(cell)
        return rows


@hookimpl
def extra_template_vars(datasette, request, database, table, view_name):
    if view_name == "table" and request and table:
        return {
            "cell_links": CellLinks(datasette, request, database, table),
            "cell_filters": CellFilters,
        }
