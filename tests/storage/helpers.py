import hashlib
from pathlib import Path

from scribe.storage.database import Database
from scribe.storage.migrator import SCRIPT_LOCATION


def opened(db_dir: Path, script_location: Path = SCRIPT_LOCATION) -> Database:
    db = Database(db_dir / "scribe.db", script_location)
    db.open()
    return db


def digest_tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): (
            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "folder"
        )
        for path in root.rglob("*")
    }
