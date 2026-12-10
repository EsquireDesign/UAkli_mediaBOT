#!/usr/bin/env bash
# Installs the tested menu release on the existing UAkli VM; does not alter data or settings.
set -Eeuo pipefail
umask 077
die() { printf '%s\n' "$*" >&2; exit 1; }
[[ "$(hostname -s)" == uakli-bot ]] || die "WRONG HOST: run this in SSH on uakli-bot."
cd "$HOME/uakli-bot"
home_dir=$(pwd -P)
service=uakli-bot.service
[[ "$(systemctl show -p WorkingDirectory --value "$service")" == "$home_dir" ]] ||
  die "WRONG SERVICE DIRECTORY: no changes made."
systemctl is-active --quiet "$service" || die "SERVICE NOT ACTIVE: no changes made."
exec 9>.event-menu-install.lock
flock -n 9 || die "AN UPDATE IS ALREADY RUNNING."

old_main=a8725639477c96ba883e35546bff25a5b3565d3895b5bde6954d1f73dc0bbf83
old_db=c6f5b4aed018ab5437856f3ce13edbda45a1e35cc7c9ca69e28241d5568a3a54
new_main=af4ee83b42d572093190505eabf2d3285d35159d1d7f6d05a6c3b4a39d98c8db
new_db=5ba7904f62a35b58deb8be06150027a37fd5b954c96ce5aec5dd5f76069d32a9
verify() { printf '%s  %s\n%s  %s\n' "$1" "$2" "$3" "$4" | sha256sum --status -c; }
if verify "$new_main" app/main.py "$new_db" app/db.py; then
  printf 'MENU ACTIVE (already installed)\n'
  exit 0
fi
verify "$old_main" app/main.py "$old_db" app/db.py || die "VERSION MISMATCH: no changes made."

stage=$(mktemp -d "$home_dir/.event-menu-stage.XXXXXX")
backup=
rollback=0
cleanup() {
  local result=$?
  trap - EXIT
  set +e
  if [[ $rollback == 1 ]]; then
    if sudo systemctl stop "$service" &&
      cp -p -- "$backup/main.py" app/main.py &&
      cp -p -- "$backup/db.py" app/db.py &&
      sudo systemctl start "$service" && systemctl is-active --quiet "$service"; then
      printf 'ROLLED BACK: previous version is active.\n' >&2
    else
      printf 'ROLLBACK NEEDS ATTENTION: backups are in %s\n' "$backup" >&2
    fi
  fi
  rm -f -- "$stage/main.py" "$stage/db.py"
  rmdir -- "$stage" 2>/dev/null || true
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
src='https://raw.githubusercontent.com/EsquireDesign/UAkli_mediaBOT/b0effc9ae2dc91bcf09a10180b0569488d9bff62/app'
for name in main db; do
  curl -fSs --proto '=https' --connect-timeout 12 --max-time 40 "$src/$name.py" -o "$stage/$name.py"
done
verify "$new_main" "$stage/main.py" "$new_db" "$stage/db.py" || die "DOWNLOAD CHECKSUM FAILED: no changes made."
.venv/bin/python - "$stage" <<'PY'
import ast, pathlib, sys
for p in pathlib.Path(sys.argv[1]).glob("*.py"):
    ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
PY
queue() {
  .venv/bin/python - <<'PY'
from pathlib import Path
from dotenv import dotenv_values
import sqlite3
cfg = dotenv_values(".env")
db = Path(cfg.get("DATA_DIR") or "./data").resolve() / "bot.sqlite3"
with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
    print(conn.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','processing')").fetchone()[0])
PY
}
pending=$(queue)
[[ "$pending" == 0 ]] || die "QUEUE BUSY ($pending): let the bot finish and run again."
sudo -v
backup=$(mktemp -d "$home_dir/.event-menu-backup.XXXXXX")
cp -p -- app/main.py app/db.py "$backup/"
rollback=1
sudo systemctl stop "$service"
pending=$(queue)
[[ "$pending" == 0 ]] || die "QUEUE BUSY ($pending): leaving the previous version in place."
chmod --reference=app/main.py "$stage/main.py"
chmod --reference=app/db.py "$stage/db.py"
mv -- "$stage/main.py" app/main.py
mv -- "$stage/db.py" app/db.py
sudo systemctl start "$service"
pid=$(systemctl show -p MainPID --value "$service")
sleep 8
systemctl is-active --quiet "$service"
[[ "$pid" != 0 && "$pid" == "$(systemctl show -p MainPID --value "$service")" ]] || die "SERVICE RESTARTED UNEXPECTEDLY."
rollback=0
printf 'MENU ACTIVE\n'
