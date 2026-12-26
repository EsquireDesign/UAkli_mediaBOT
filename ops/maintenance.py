import re
def patch(s):
    if 'from app.cache import release' in s:
        raise ValueError("Already patched")
    start = 'file = await application.bot.get_file(job["telegram_file_id"])'
    if start in s:
        s = s.replace(start, start[:-1]+', read_timeout=1800, connect_timeout=30, write_timeout=60, pool_timeout=60)')
    if 'read_timeout=1800' not in s:
        raise ValueError("Check get_file timeout")
    marker = '            STORE.completed(job["id"], drive_id)'
    if s.count(marker)!=1 or 'file.download_to_drive(custom_path=path)' not in s:
        raise ValueError("Unknown worker layout")
    s = s.replace(marker, marker + """
            if drive_id and SETTINGS.get("TELEGRAM_LOCAL_API_URL"):
                try:
                    from app.cache import release
                    await asyncio.to_thread(release, file.file_path, path)
                except Exception:
                    logging.warning("Cache cleanup skipped for completed upload")""")
    # Keep confirmation failures out of upload retries.
    pat = r'(?m)^            await application\.bot\.send_message\(job\["chat_id"\], [^\n]+\)$'
    def protect(m):
        return '            try:\n    '+m[0]+'\n            except Exception:\n                logging.warning("Upload completed but notification failed")'
    s = re.sub(pat, protect, s, count=1)
    compile(s, "main.py", "exec")
    return s

import os, sqlite3, tempfile, time, subprocess, sys
from pathlib import Path

def run(*args):
    subprocess.run(args, check=True)

def replace(path, content):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        f.write(content)
    os.replace(f.name, path)

def purge(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT count(*) FROM jobs WHERE status IN ('processing','queued')").fetchone()[0]:
            raise RuntimeError("Queue busy")
        return db.execute("DELETE FROM jobs WHERE status='failed'").rowcount


if __name__ == "__main__":
    if sys.argv[1:] != ["--delete-failed"]:
        sys.exit("From repo root run python3 ops/maintenance.py --delete-failed with an idle queue")
    db = sqlite3.connect("file:data/bot.sqlite3?mode=rw", uri=True)
    print("Failed rows removed:", purge(db))
