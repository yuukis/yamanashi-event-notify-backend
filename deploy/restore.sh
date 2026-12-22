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

container=yamanashi-event-notify-backend
# Two restores at the same time would undo each other. The lock is on this directory.
exec 9< .
if ! flock -n 9; then
    echo "Another restore is running" >&2
    exit 1
fi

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

stop_app() {
    local running
    docker compose stop || return 1
    running=$(docker ps -q --filter "name=^$container\$") || return 1
    [ -z "$running" ]
}

finish() {
    status=$?
    # Putting the database back must not stop halfway, even if the terminal is gone.
    set +e
    trap '' HUP INT TERM PIPE
    rm -f "$prepared"
    if [ "$replacing" = yes ]; then
        echo "Restoring failed. Putting the original database back." >&2 \
            || exec > /dev/null 2>&1
        if ! stop_app; then
            # Moving the files of a running app would damage the database.
            echo "The app could not be stopped, so no files were moved back." >&2
            if [ -e "$saved" ]; then
                echo "The original database is in $saved." >&2
                echo "See docs/deployment.ja.md to put it back." >&2
            fi
            exit 1
        fi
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
        docker compose up -d --no-build
    fi
    exit "$status"
}
trap finish EXIT
trap 'exit 1' HUP INT TERM

if [ -e "$backup-journal" ]; then
    echo "$backup has an unfinished transaction ($backup-journal)." >&2
    echo "See docs/deployment.ja.md to finish it first, or use another backup." >&2
    exit 1
fi

# "docker compose stop" ignores containers of other projects without an error, and
# replacing the database of a running app would damage it.
existing=$(docker ps -aq --no-trunc --filter "name=^$container\$")
if [ -n "$existing" ] && [[ "$(docker compose ps -aq backend)" != *"$existing"* ]]; then
    echo "$container belongs to another Compose project." >&2
    echo "Set COMPOSE_PROJECT_NAME to the project name it was started with." >&2
    exit 1
fi

# Docker would create a missing directory as root, which the app cannot use.
if [ ! -d instance ]; then
    mkdir -m 700 instance
fi
chown 10001:10001 instance

# Check the backup in a throwaway container before touching anything. Seen
# events are cleared, because restoring an old list would send notifications for
# later events again. The next check then only records the current events.
docker compose run --rm --no-deps -T backend python -c '
import os
import shutil
import sqlite3
import sys
import tempfile

if os.environ.get("DATABASE_URI") not in (None, "", "sqlite:///subscriptions.db"):
    sys.exit("DATABASE_URI is set, but only instance/subscriptions.db is supported")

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
stop_app
# An unfinished transaction belongs to the old database, so keep them together.
# It can also be there without the database, and must not be applied to the backup.
if [ -e "$database-journal" ]; then
    mv "$database-journal" "$saved-journal"
fi
if [ -e "$database" ]; then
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
