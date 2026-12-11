"""The database schema as numbered steps (design D10).

Step n brings the data from `user_version` n-1 to n. A released step is never edited: add a new one.
Each string is one SQL statement.

Restore accepts a backup only if its `sqlite_master` equals what replaying the steps up to its
`user_version` creates. So all of the schema comes from here, and a step (an `ALTER TABLE`, say)
must leave the same text however many steps are applied at once.
"""

MIGRATIONS: tuple[tuple[str, ...], ...] = (
    (
        "CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        "CREATE TABLE files(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, path TEXT NOT NULL UNIQUE,"
        " size INTEGER NOT NULL, created_at TEXT NOT NULL, details TEXT NOT NULL)",
    ),
)
