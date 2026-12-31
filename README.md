# Datasette on Fedora

A loopback service for browsing private SQLite data with Datasette **1.0a44**,
the map and HTML extensions, Charts, Agent, and the alpha write UI. Only explicitly
listed files are loaded. Every HTTP route requires a verified Cloudflare Access
identity, including static assets, JSON endpoints, and plugin routes.

## Configure

1. Install the pinned requirements on a dedicated host or in the container.
2. Keep the profile outside the checkout with mode 0600. Start with
   `config.example.yaml`, set the issuer, application audience and account,
   and list absolute database paths. Each key must match the database stem.
3. For small producers that also store private settings, select only data
   tables and audited views. Run `python3 projection.py /private/profile.yaml`
   initially and after producer changes. A failed rebuild keeps the prior
   projection. Keep application credentials out of SQLite.
4. Start `python3 service.py /private/profile.yaml`. The process binds only to
   loopback on port 18002. The user unit under `deploy/systemd` is a template.
   Front it with your authenticated reverse proxy and Access application.
   Preserve the signed assertion. A missing or invalid assertion returns 403.

Tables default to read-only. Add individual table names to `editable` only if
the account should insert, update and delete rows. For a projection, these writes
land in the producer's existing tables and become visible on the next refresh.
Use stable primary keys and avoid joins with private state. Downloading whole
databases is disabled. Read SQL is available to the verified account, so all
materialized tables must be appropriate for that account.

Charts appears on table and query pages. The verified viewer can open
`/-/agent` for interactive chat. Background agents require a separate
permission. Chat needs a tool-capable model available to the service.
The default internal database holds conversations in memory until restart.

## Filter a table by clicking

On a table or view, click a value to filter that column across all pages.
The links keep other filters and sorting and return to the first page.
Use **Clear filters** to start over. Row links, foreign keys, URLs and file
downloads keep their original actions. Use the small funnel beside them to
filter instead.

- A date selects its entire calendar day in the display timezone (UTC by
  default). The **on day** filter accepts YYYY-MM-DD.
- Click a tag to find that whole tag. For example, `#art` matches `art` and
  excludes `artwork`. Matching is case sensitive. Additional tags narrow the
  results. The funnel beside a group matches the complete cell.
- Hashtags work in plain text. Tag columns such as `tags`, `book_tags`,
  `tags_json`, `hashtags`, `labels`, `keywords` and `etichette` also accept
  JSON string arrays or lists separated by commas, semicolons, pipes,
  tabs or line breaks. Use JSON for tags containing separators.
- Empty strings and NULL have separate filters. Binary, multiline and long
  values use a SHA-256 digest so the entire value stays out of the URL.

These are read filters. They leave the stored values and row actions intact.
Saved SQL query results and individual row pages retain their original layout.

## Validation

Public CI runs standard-library tests, a Chrome smoke test, static checks and
a container build on a standard hosted runner. Fixtures use temporary databases
and an ephemeral signing key. Security checks scan Git history and dependencies.
Production credentials and data are never needed by CI.

Before upgrading the alpha, test projection refreshes, authentication failures,
read queries and a complete write round trip on synthetic data. Preserve a
verified backup of each producer and reconcile writes before rolling back.

## Optional browsing profile

Add the following to the private profile to enable a compact catalogue. Configure
display labels and saved read-only queries per database. Use the same database
keys as the main profile. Empty tables return to the menu on the next request
after the first row is added. **Show all** restores Datasette's native listing.

```yaml
browsing:
  timezone: Europe/Paris
  hide_empty: true
  databases:
    example:
      title: Notebook
      labels: {notes: Entries}
      columns: {created_at: Created}
      hide: [maintenance]
      queries:
        recent:
          title: Recent entries
          description: The 50 most recent notes.
          sql: select created_at, title from notes order by created_at desc limit 50
```

The display layer formats ISO dates and named Unix timestamps as day/month/year
with a two-digit year and 24-hour time. Hover over a date to see its source.
Calendar dates use midnight. Naive times are local except for columns ending in
`_utc` or listed in `browsing.naive_utc`. Exact filters, edits, exports and API
values use the original data. Navigation choices grant no permissions and do not
restrict SQL or direct links. Keep sensitive data out of every served database.

## Daily timeline

The optional `/-/timeline` page merges starts from independently readable tables.
Add a `timeline` mapping under `browsing`, alongside `databases`, with entries
such as `example: {table: events, start: started_utc, end: ended_utc}`. The example
assumes a registered, already filtered database called `example`. Each table
must have a rowid and an index on its UTC ISO start column. Use `dates: true`
for a calendar day column instead. Optional `seconds` and `kind` settings identify
approved duration and type fields. The optional `note` appears under the source.

Use `/-/timeline.json?day=2026-07-02` for JSON. A day runs from local midnight
up to the next local midnight. Only event starts are included. Source counts
cover the day, and the next link continues a page of at most 120 events.
Separate reads can see different commits. Restart at the first page after
source changes. Permission checks run before queries. The reader uses up to
three simultaneous sources, a 600 ms SQL budget per query and a five-second
collection deadline. A partial response identifies unavailable sources.

For private producers, use the separate `time_projection.py` helper outside
the web process to publish only validated date, time and fixed category values.
Supply microsecond offsets since the Unix epoch or Python calendar dates.
The host owns the source adapter, field policy and refresh interval. Never
mount a producer file in the application just to obtain a time column.
