"""Reject files outside the public source manifest. Never print private filenames."""

import subprocess
from pathlib import Path

manifest = (Path(__file__).parent / "sources.txt").read_text().splitlines()
tracked = subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\x00")[:-1]
if sorted(manifest) != sorted(tracked):
    raise SystemExit("Tree differs from the reviewed source manifest")
for filename in manifest:
    path = Path(filename)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 250_000:
        raise SystemExit("Unexpected file type or size")
    data = path.read_bytes()
    if (
        b"\x00" in data
        or data.startswith(b"SQLite format")
        or path.suffix
        in {".db", ".sqlite", ".sqlite3", ".pem", ".key", ".env", ".ini", ".csv", ".log", ".json"}
    ):
        raise SystemExit("Unexpected binary or data file")
    data.decode("utf-8")
