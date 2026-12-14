"""Schema generation 1 as released in v0.1.0 and v0.1.1, copied from `MIGRATIONS[0]`. Never edit."""

V1_STATEMENTS: tuple[str, ...] = (
    "CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE files(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, path TEXT NOT NULL UNIQUE,"
    " size INTEGER NOT NULL, created_at TEXT NOT NULL, details TEXT NOT NULL)",
)
