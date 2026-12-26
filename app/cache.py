"""Remove only the exact local Bot API media copy after a committed upload."""
import hashlib
import logging
from pathlib import Path

ROOT = Path("/var/lib/telegram-bot-api")
MEDIA = {"photos", "videos", "documents", "animations", "video_notes", "voice", "music", "audios"}


def digest(path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1048576), b""):
            h.update(block)
        return h.hexdigest()


def allowed(path, root):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        return False
    parts = path.relative_to(root).parts
    return (len(parts) == 3 and ":" in parts[0] and parts[0].split(":")[0].isdigit()
            and parts[1] in MEDIA and path.is_file() and path.stat().st_nlink == 1)


def release(source, staged, root=ROOT):
    try:
        src, copy = Path(source), Path(staged)
        if not allowed(src, root) or src.samefile(copy):
            return False
        before = src.stat()
        if before.st_size != copy.stat().st_size or digest(src) != digest(copy):
            return False
        after = src.stat()
        if (before.st_ino, before.st_mtime_ns) != (after.st_ino, after.st_mtime_ns):
            return False
        src.unlink()
        logging.info("Released %d Telegram cache bytes", before.st_size)
        return True
    except Exception:
        # Paths can include the token. Never log them or retry a completed job.
        logging.warning("Skipped local media cleanup")
        return False
