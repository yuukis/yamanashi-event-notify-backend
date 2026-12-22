#!/bin/bash
# CI only: checks backup.sh and restore.sh with real Docker and systemd.
# It changes the database and system settings, so never run it on a server.
set -euo pipefail

if [ "${CI:-}" != true ] && [ "${1:-}" != --ci ]; then
    echo "This test destroys data. It only runs in CI." >&2
    exit 2
fi
cd "$(dirname "$0")/.."

unit=yamanashi-event-notify-backup
backups=/var/lib/$unit

step() { echo "== $*"; }
fail() { echo "FAILED: $*" >&2; journalctl -u $unit.service --no-pager -n 30 >&2; exit 1; }
sql() {
    docker compose exec -T backend python -c "import sqlite3, sys
c = sqlite3.connect('instance/subscriptions.db')
print(*[r[0] for r in c.execute(sys.argv[1])])
c.commit()" "$1"
}
expect() { [ "$(sql "$2")" = "$1" ] || fail "expected $1 from: $2"; }
count="SELECT count(*) FROM subscription"
add() { sql "INSERT INTO subscription (endpoint, p256dh, auth) VALUES ('$1', 'a', 'b')"; }

step "Install the units"
install -D deploy/backup.sh /opt/yamanashi-event-notify-backend/deploy/backup.sh
cp deploy/$unit.service deploy/$unit.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now $unit.timer
systemctl is-active $unit.timer

step "Back up, and remove only old backups"
for name in one two three; do add $name; done
sql "INSERT INTO event_state (id, last_uids) VALUES (1, '[]')"
install -d -m 700 $backups
touch -d '20 days ago' $backups/subscriptions-old-n3.db
touch -d '5 days ago' $backups/subscriptions-recent-n3.db
systemctl start $unit.service || fail "backup"
[ ! -e $backups/subscriptions-old-n3.db ] || fail "old backup was kept"
[ -e $backups/subscriptions-recent-n3.db ] || fail "recent backup was removed"
backup=$(find $backups -name 'subscriptions-2*-n3.db')
[ "$(stat -c '%a %U' "$backup")" = '600 root' ] || fail "backup permissions"
[ "$(stat -c '%a %U' $backups)" = '700 root' ] || fail "directory permissions"

step "Refuse unusable files without touching the database"
echo garbage > /tmp/garbage.db
head -c 6000 "$backup" > /tmp/truncated.db
: > /tmp/empty.db
for file in /tmp/missing.db /tmp/garbage.db /tmp/truncated.db /tmp/empty.db; do
    if deploy/restore.sh "$file"; then fail "restored $file"; fi
    expect 3 "$count"
done
[ -z "$(find instance -name '*before-restore*')" ] || fail "database was moved"

step "Keep old backups when subscriptions disappear"
sql "DELETE FROM subscription"
touch -d '20 days ago' $backups/subscriptions-old-n3.db
for _ in 1 2; do
    if systemctl start $unit.service; then fail "loss was not reported"; fi
    [ -e $backups/subscriptions-old-n3.db ] || fail "good backup was removed"
    sleep 1
done

step "Put the original database back if the app does not start"
add original
cp .env /tmp/env
sed -i 's/^VAPID_EMAIL=.*/VAPID_EMAIL=/' .env
if deploy/restore.sh "$backup"; then fail "restore should have failed"; fi
cp /tmp/env .env
docker compose up -d
sleep 3
expect original "SELECT endpoint FROM subscription"

step "Restore"
deploy/restore.sh "$backup"
expect "one two three" "SELECT endpoint FROM subscription ORDER BY id"
expect 0 "SELECT count(*) FROM event_state"
[ "$(find instance -name '*before-restore*' | wc -l)" = 1 ] || fail "previous database not kept"

step "Fail cleanly while the app is stopped"
docker compose stop
before=$(ls $backups)
if systemctl start $unit.service; then fail "backup without the app"; fi
[ "$(ls $backups)" = "$before" ] || fail "leftover files"
docker compose start
echo "All backup checks passed"
