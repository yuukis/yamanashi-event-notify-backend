#!/bin/bash
# Replace the subscription database with a backup.
# Usage (as root): deploy/restore.sh /var/lib/yamanashi-event-notify-backup/<file>
set -euo pipefail
umask 077

if [ $# -ne 1 ] || [ ! -f "$1" ]; then
    echo "Usage: $0 <backup file>" >&2
    exit 2
fi
if [ "$(id -u)" -ne 0 ]; then
    echo "Run this as root" >&2
    exit 2
fi
backup=$(realpath "$1")
cd "$(dirname "$(realpath "$0")")/.."

database=instance/subscriptions.db
saved="$database.before-restore-$(date +%Y%m%d-%H%M%S)"
prepared=$(mktemp)
replacing=no
installed=no

wait_until_ready() {
    for _ in $(seq 15); do
        if docker compose exec -T backend python -c \
            "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/', timeout=3)" \
            > /dev/null 2>&1; then
            return 0
        fi
        sleep 1
    done
    return 1
}

finish() {
    status=$?
    rm -f "$prepared"
    if [ "$replacing" = yes ]; then
        echo "Restoring failed. Putting the original database back." >&2
        docker compose stop || true
        # A leftover journal must never be applied to the other database.
        if [ "$installed" = yes ]; then
            rm -f "$database" "$database-journal"
        fi
        if [ -e "$saved" ]; then
            mv "$saved" "$database"
        fi
        if [ -e "$saved-journal" ]; then
            mv "$saved-journal" "$database-journal"
        fi
        docker compose up -d --no-build || true
    fi
    exit "$status"
}
trap finish EXIT

# Check the backup in a throwaway container before touching anything. Seen
# events are cleared, because restoring an old list would send notifications for
# later events again. The next check then only records the current events.
docker compose run --rm --no-deps -T backend python -c '
import os
import shutil
import sqlite3
import sys
import tempfile

with tempfile.TemporaryDirectory() as directory:
    path = os.path.join(directory, "restore.db")
    with open(path, "wb") as f:
        shutil.copyfileobj(sys.stdin.buffer, f)
    try:
        db = sqlite3.connect(path)
        result = db.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            sys.exit(f"Integrity check failed: {result}")
        count = db.execute("SELECT count(*) FROM subscription").fetchone()[0]
        db.execute("DROP TABLE IF EXISTS event_state")
        db.commit()
        db.close()
    except sqlite3.Error as ex:
        sys.exit(f"Not a usable backup: {ex}")
    with open(path, "rb") as f:
        shutil.copyfileobj(f, sys.stdout.buffer)
print(f"Subscriptions in the backup: {count}", file=sys.stderr)
' < "$backup" > "$prepared"
if [ "$(head -c 15 "$prepared")" != "SQLite format 3" ]; then
    echo "Could not prepare the backup" >&2
    exit 1
fi

replacing=yes
docker compose stop
if [ -e "$database" ]; then
    # An unfinished transaction belongs to the old database, so keep them together.
    if [ -e "$database-journal" ]; then
        mv "$database-journal" "$saved-journal"
    fi
    mv "$database" "$saved"
fi
installed=yes
install -m 600 -o 10001 -g 10001 "$prepared" "$database"
docker compose up -d --no-build
wait_until_ready
replacing=no

echo "Restored $backup"
if [ -e "$saved" ]; then
    echo "The previous database is in $saved. Delete it when it is no longer needed."
fi
