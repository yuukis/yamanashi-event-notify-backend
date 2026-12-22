#!/bin/bash
# Back up the subscription database from the running container.
# Run by yamanashi-event-notify-backup.service, which sets STATE_DIRECTORY.
set -euo pipefail
umask 077

container=${CONTAINER:-yamanashi-event-notify-backend}
keep_days=${KEEP_DAYS:-14}
directory=${STATE_DIRECTORY:?}

file="$directory/subscriptions-$(date +%Y%m%d-%H%M%S).db"
partial="$file.partial"
trap 'rm -f "$partial"' EXIT

# The copy is streamed out instead of being written to instance/, so root never
# has to open files in a directory that the container controls.
docker exec -i "$container" python - > "$partial" <<'PYTHON'
import os
import shutil
import sqlite3
import sys
import tempfile

with tempfile.TemporaryDirectory() as directory:
    path = os.path.join(directory, "backup.db")
    source = sqlite3.connect("file:/app/instance/subscriptions.db?mode=ro", uri=True)
    copy = sqlite3.connect(path)
    source.backup(copy)
    result = copy.execute("PRAGMA integrity_check").fetchone()[0]
    if result != "ok":
        sys.exit(f"Integrity check failed: {result}")
    count = copy.execute("SELECT count(*) FROM subscription").fetchone()[0]
    copy.close()
    with open(path, "rb") as f:
        shutil.copyfileobj(f, sys.stdout.buffer)
print(f"Subscriptions: {count}", file=sys.stderr)
PYTHON

if [ "$(head -c 15 "$partial")" != "SQLite format 3" ]; then
    echo "The backup is not a SQLite database" >&2
    exit 1
fi
mv "$partial" "$file"
echo "Created $file"

# Reached only after a successful backup, so failures never use up old copies.
find "$directory" -maxdepth 1 -type f -name 'subscriptions-*.db' \
    -mtime "+$keep_days" -print -delete
