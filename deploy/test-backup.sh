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

# A CI machine has neither of these; a server does, even if --ci is given.
for path in /opt/yamanashi-event-notify-backend $backups; do
    if [ -e "$path" ]; then
        echo "$path exists, so this looks like a real server. Nothing was changed." >&2
        exit 2
    fi
done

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

step "Refuse a backup with an unfinished transaction"
# Leaves changes in hot.db that SQLite undoes with hot.db-journal.
cp "$backup" /tmp/hot.db
python3 - <<'PYTHON'
import os
import sqlite3
db = sqlite3.connect("/tmp/hot.db")
db.execute("PRAGMA cache_size = 1")
db.execute("UPDATE subscription SET endpoint = 'unfinished' || id")
db.executemany("INSERT INTO subscription (endpoint, p256dh, auth) VALUES (?, 'a', 'b')",
               [(f"{i}" * 100,) for i in range(1000)])
os._exit(0)
PYTHON
[ -s /tmp/hot.db-journal ] || fail "no journal to test with"
if deploy/restore.sh /tmp/hot.db; then fail "restored an unfinished transaction"; fi
expect 3 "$count"

step "Refuse to replace the database of another Compose project"
if COMPOSE_PROJECT_NAME=other deploy/restore.sh "$backup"; then fail "restored"; fi
expect 3 "$count"
[ -z "$(find instance -name '*before-restore*')" ] || fail "database was moved"

step "Refuse to work on the wrong database"
cp .env /tmp/env
echo 'DATABASE_URI=sqlite:////tmp/other.db' >> .env
docker compose up -d
if systemctl start $unit.service; then fail "backed up the wrong database"; fi
journalctl -u $unit.service -n 10 | grep 'DATABASE_URI is set' || fail "reason not reported"
if deploy/restore.sh "$backup"; then fail "restored the wrong database"; fi
[ -z "$(find instance -name '*before-restore*')" ] || fail "database was moved"
cp /tmp/env .env
docker compose up -d
sleep 3

step "Keep old backups when subscriptions disappear"
sql "DELETE FROM subscription"
touch -d '20 days ago' $backups/subscriptions-old-n3.db
# systemd refuses more than 5 starts in 10 seconds, and this is the third.
if systemctl start $unit.service; then fail "loss was not reported"; fi
[ -e $backups/subscriptions-old-n3.db ] || fail "good backup was removed"
sleep 1
add new1
add new2
if systemctl start $unit.service; then fail "new subscriptions hid the loss"; fi
[ -e $backups/subscriptions-old-n3.db ] || fail "good backup was removed"
sleep 1
rm $backups/SUBSCRIPTIONS_DROPPED
systemctl start $unit.service || fail "backup after the loss was handled"
[ ! -e $backups/subscriptions-old-n3.db ] || fail "old backup was kept"
sql "DELETE FROM subscription"

step "Put the original database back if the app does not start"
add original
sed -i 's/^VAPID_EMAIL=.*/VAPID_EMAIL=/' .env
if deploy/restore.sh "$backup"; then fail "restore should have failed"; fi
cp /tmp/env .env
docker compose up -d
sleep 3
expect original "SELECT endpoint FROM subscription"

step "Put the original database back if the connection is lost"
python3 - "$backup" <<'PYTHON'
import glob
import os
import pty
import select
import sys
pid, terminal = pty.fork()
if pid == 0:
    os.execv("deploy/restore.sh", ["deploy/restore.sh", sys.argv[1]])
while not glob.glob("instance/*before-restore*"):
    if select.select([terminal], [], [], 0.05)[0]:
        os.read(terminal, 1024)
os.close(terminal)
if os.waitpid(pid, 0)[1] == 0:
    sys.exit("restore should have been interrupted")
PYTHON
[ -z "$(find instance -name '*before-restore*')" ] || fail "database was not put back"
sleep 3
expect original "SELECT endpoint FROM subscription"

step "Refuse to run twice at the same time"
if flock . deploy/restore.sh "$backup" 2> /tmp/log; then fail "restored"; fi
grep 'Another restore is running' /tmp/log || fail "reason not reported"
expect original "SELECT endpoint FROM subscription"

step "Leave the files alone if the app cannot be stopped"
mkdir /tmp/bin
cat > /tmp/bin/docker <<SCRIPT
#!/bin/bash
if [[ "\$*" =~ ^compose\ (stop|exec) ]] && compgen -G 'instance/*before-restore*'; then
    exit 1
fi
exec $(command -v docker) "\$@"
SCRIPT
chmod +x /tmp/bin/docker
if PATH="/tmp/bin:$PATH" deploy/restore.sh "$backup"; then fail "restored"; fi
expect "one two three" "SELECT endpoint FROM subscription ORDER BY id"
# Put it back as described in docs/deployment.ja.md.
docker compose stop
rm -f instance/subscriptions.db instance/subscriptions.db-journal
mv instance/subscriptions.db.before-restore-* instance/subscriptions.db
docker compose up -d
sleep 3
expect original "SELECT endpoint FROM subscription"

step "Restore"
deploy/restore.sh "$backup"
expect "one two three" "SELECT endpoint FROM subscription ORDER BY id"
expect 0 "SELECT count(*) FROM event_state"
[ "$(find instance -name '*before-restore*' | wc -l)" = 1 ] || fail "previous database not kept"

step "Restore when only the journal is left"
docker compose stop
rm instance/subscriptions.db
cp /tmp/hot.db-journal instance/subscriptions.db-journal
deploy/restore.sh "$backup"
expect "one two three" "SELECT endpoint FROM subscription ORDER BY id"
expect ok "PRAGMA integrity_check"

step "Restore when the whole directory is missing or was created by root"
for create in true "mkdir instance"; do
    docker compose down
    rm -r instance
    $create
    deploy/restore.sh "$backup"
    [ "$(stat -c %u instance)" = 10001 ] || fail "directory owner"
    expect 3 "$count"
done

step "Fail cleanly while the app is stopped"
docker compose stop
before=$(ls $backups)
if systemctl start $unit.service; then fail "backup without the app"; fi
[ "$(ls $backups)" = "$before" ] || fail "leftover files"
docker compose start
echo "All backup checks passed"
