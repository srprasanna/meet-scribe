"""The database schema as numbered steps (design D10).

Step n brings the data from `user_version` n-1 to n. A released step is never edited: add a new one.
Each string is one SQL statement.
"""

MIGRATIONS: tuple[tuple[str, ...], ...] = (
    (
        "CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        "CREATE TABLE files(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, path TEXT NOT NULL UNIQUE,"
        " size INTEGER NOT NULL, created_at TEXT NOT NULL, details TEXT NOT NULL)",
    ),
)
