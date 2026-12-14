"""Alembic environment (design D4).

In the core, `scribe.storage.migrator.migrate` passes a live SQLAlchemy connection in
`config.attributes["connection"]` and owns the transaction (D7). `migrator.make_config` passes the
raw `sqlite3` connection instead (for commands such as `check`), which is wrapped without ever
being closed. This file never opens a database of its own in the core and never reads logging
configuration.

For developers and CI (repo-root `alembic.ini`) there is no connection: the database file is named
with `-x db=<name>`, e.g. `uv run alembic -x db=ci.db upgrade head`.
"""

import sqlite3

from alembic import context
from sqlalchemy import create_engine

from scribe.storage.migrator import connect
from scribe.storage.models import Base

config = context.config
target_metadata = Base.metadata

connection = config.attributes.get("connection")
if isinstance(connection, sqlite3.Connection):
    with connect(connection) as wrapped:
        context.configure(connection=wrapped, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
elif connection is not None:
    context.configure(connection=connection, target_metadata=target_metadata)
    context.run_migrations()
else:
    db = context.get_x_argument(as_dictionary=True).get("db")
    if not db:
        raise SystemExit("name the database file: alembic -x db=<name> ...")
    engine = create_engine(f"sqlite:///{db}")
    try:
        with engine.connect() as cli_connection:
            context.configure(connection=cli_connection, target_metadata=target_metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
