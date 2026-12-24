# Security and privacy

This repository publishes application code only. Use synthetic fixtures in tests.
Keep personal data, deployment profiles, tokens, local overrides, logs, backups,
and SQLite sidecars outside the checkout. Use a protected data directory (0700),
private files (0600), and a credential manager. Standard SQLite is not encrypted.

Please use the repository's private vulnerability reporting channel if available.
Do not post credentials, captures, personal examples, or production error logs in issues.

Public CI uses standard GitHub-hosted Ubuntu runners, read-only repository access,
and no deployment credentials. It neither contacts live accounts nor publishes artifacts.
Review the source manifest and all reachable commits before distribution.
