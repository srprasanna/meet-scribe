# Released-format fixtures

`v0.1.0/` and `v0.1.1/` each hold a `scribe.db` and a `backup.zip` made by that release's own code
(`user_version` 1, tables `settings` and `files`, no `alembic_version`). They are never
regenerated: they stand for data that real users have.

How they were made, for each tag:

```
git worktree add ../ms-<tag> <tag>
PYTHONPATH=../ms-<tag>/src uv run python tests/storage/fixtures/make_fixtures.py tests/storage/fixtures/<tag>
git worktree remove ../ms-<tag>
```

`make_fixtures.py` prints `scribe.__file__`, which must lie inside `../ms-<tag>`.

Contents: settings `theme`="dark", `nested`={"a": [1, 2]}, `unicode`="café"; files `a.flac` and
`日本語.flac` (kind `recording`). The backup holds both files.

`v1_migrations.py` holds the generation-1 SQL statements as released, so tests can still compare
against them after `scribe.storage.migrations` is replaced.
