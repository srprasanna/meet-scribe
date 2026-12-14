"""Alembic revisions of the database schema (`env.py`, `script.py.mako`, `versions/`).

`MIGRATIONS` is re-exported from `legacy` only until `Database` and `restore` move onto the
revisions; it goes away with `legacy.py`.
"""

from scribe.storage.migrations.legacy import MIGRATIONS

__all__ = ["MIGRATIONS"]
