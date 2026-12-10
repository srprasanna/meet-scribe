from collections.abc import Sequence
from pathlib import Path

from scribe.storage.database import Database
from scribe.storage.migrations import MIGRATIONS


def opened(db_dir: Path, migrations: Sequence[Sequence[str]] = MIGRATIONS) -> Database:
    db = Database(db_dir / "scribe.db", migrations)
    db.open()
    return db
