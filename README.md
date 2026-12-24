# Datasette on Fedora

A loopback service for browsing private SQLite data with Datasette **1.0a41**,
the map and HTML extensions, and the alpha write UI. Only explicitly listed
files are loaded. Every HTTP route requires a verified Cloudflare Access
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

## Validation

Public CI runs standard-library tests, a Chrome smoke test, static checks and
a container build on a standard hosted runner. Fixtures use temporary databases
and an ephemeral signing key. Security checks scan Git history and dependencies.
Production credentials and data are never needed by CI.

Before upgrading the alpha, test projection refreshes, authentication failures,
read queries and a complete write round trip on synthetic data. Preserve a
verified backup of each producer and reconcile writes before rolling back.
