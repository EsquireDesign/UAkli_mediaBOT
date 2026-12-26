import unittest
import tempfile
from pathlib import Path
from app.cache import release

class CacheTest(unittest.TestCase):
    def test_release(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            media = root/"123:fake"/"videos"
            media.mkdir(parents=True)
            staged = root/"staged"
            staged.write_bytes(b"test")
            src = media/"file_1.mp4"
            src.write_bytes(b"fail")
            self.assertFalse(release(src,staged,root))
            link = media/"link"
            link.symlink_to(staged)
            self.assertFalse(release(link,staged,root))
            private = media.parent/"db.sqlite"
            private.write_bytes(b"test")
            self.assertFalse(release(private,staged,root))
            src.write_bytes(b"test")
            self.assertTrue(release(src,staged,root))
            self.assertFalse(src.exists())
            self.assertTrue(private.exists() and staged.exists())
