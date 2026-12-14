"""Builds scribe.db and backup.zip with whatever `scribe.storage` is on PYTHONPATH.

Usage: PYTHONPATH=<checkout>/src python make_fixtures.py <out_dir>   (see README.md)
"""

import io
import shutil
import sys
import tempfile
from pathlib import Path

import scribe
from scribe.storage.backup import create_backup
from scribe.storage.database import Database
from scribe.storage.files import FileStore


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "data"
        (root / "db").mkdir(parents=True)
        (root / "files").mkdir()
        db = Database(root / "db" / "scribe.db")
        db.open()
        db.set("theme", "dark")
        db.set("nested", {"a": [1, 2]})
        db.set("unicode", "café")
        files = FileStore(db, root / "files")
        files.add("recording", "a.flac", io.BytesIO(b"first recording"))
        files.add("recording", "日本語.flac", io.BytesIO(b"second recording"))
        result = create_backup(db, files, root, out / "backup.zip")
        assert result.ok, result
        db.close()
        shutil.copyfile(root / "db" / "scribe.db", out / "scribe.db")
    print(scribe.__file__)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
