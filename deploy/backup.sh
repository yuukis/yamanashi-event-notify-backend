#!/bin/bash
# Back up the subscription database from the running container.
# Run by yamanashi-event-notify-backup.service, which sets STATE_DIRECTORY.
set -euo pipefail
umask 077

container=${CONTAINER:-yamanashi-event-notify-backend}
keep_days=${KEEP_DAYS:-14}
directory=${STATE_DIRECTORY:?}

partial="$directory/backup.partial"
log=$(mktemp)
trap 'rm -f "$partial" "$log"' EXIT

# The copy is streamed out instead of being written to instance/, so root never
# has to open files in a directory that the container controls.
if ! docker exec -i "$container" python - > "$partial" 2> "$log" <<'PYTHON'
import os
import shutil
import sqlite3
import sys
import tempfile

if os.environ.get("DATABASE_URI") not in (None, "", "sqlite:///subscriptions.db"):
    sys.exit("DATABASE_URI is set, but only instance/subscriptions.db is supported")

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
then
    cat "$log" >&2
    exit 1
fi
cat "$log" >&2
count=$(sed -n 's/^Subscriptions: \([0-9]\{1,9\}\)$/\1/p' "$log")

if [ -z "$count" ] || [ "$(head -c 15 "$partial")" != "SQLite format 3" ]; then
    echo "The backup is not a SQLite database" >&2
    exit 1
fi

# The number of subscriptions is part of the name (-n123), so that a sudden
# loss can be noticed by comparing with every backup that is still kept. A drop
# is remembered in $dropped until an administrator deletes that file: otherwise
# new subscriptions would hide the loss, and the good backups would expire.
dropped="$directory/SUBSCRIPTIONS_DROPPED"
# Backups older than this file are not compared, since their drop was reported.
compare_from="$directory/.compare-from"
most=0
for old in "$directory"/subscriptions-*-n*.db; do
    if [ "$compare_from" -nt "$old" ]; then
        continue
    fi
    number=${old##*-n}
    number=${number%.db}
    if [[ $number =~ ^[0-9]+$ ]] && [ "$number" -gt "$most" ]; then
        most=$number
    fi
done

if [ $((count * 2)) -lt "$most" ]; then
    echo "$(date '+%F %T'): subscriptions dropped from $most to $count" >> "$dropped"
fi
if [ -e "$dropped" ]; then
    touch -r "$partial" "$compare_from"
fi

file="$directory/subscriptions-$(date +%Y%m%d-%H%M%S)-n$count.db"
mv "$partial" "$file"
echo "Created $file"

if [ -e "$dropped" ]; then
    cat "$dropped" >&2
    echo "Old backups are kept until $dropped is deleted." >&2
    exit 1
fi

# Reached only if all is well, so failures never use up good old backups.
find "$directory" -maxdepth 1 -type f -name 'subscriptions-*.db' \
    -mtime "+$keep_days" -print -delete
