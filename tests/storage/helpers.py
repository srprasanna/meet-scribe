import hashlib
from collections.abc import Sequence
from pathlib import Path

from scribe.storage.database import Database
from scribe.storage.migrations import MIGRATIONS


def opened(db_dir: Path, migrations: Sequence[Sequence[str]] = MIGRATIONS) -> Database:
    db = Database(db_dir / "scribe.db", migrations)
    db.open()
    return db


def digest_tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): (
            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "folder"
        )
        for path in root.rglob("*")
    }
