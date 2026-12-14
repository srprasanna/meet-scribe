"""Temporary revision folders: the real baseline plus synthetic later generations."""

import shutil
from collections.abc import Sequence
from pathlib import Path

from scribe.storage.migrator import SCRIPT_LOCATION, generation_revision

_REVISION = '''"""Synthetic generation {generation} for tests."""

from alembic import op

revision = {revision!r}
down_revision = {down_revision!r}
branch_labels = None
depends_on = None

STATEMENTS = {statements!r}


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)
    op.execute("PRAGMA user_version = {generation}")


def downgrade() -> None:
    raise NotImplementedError
'''


def make_script_location(tmp_path: Path, *steps: Sequence[str]) -> Path:
    """A revisions folder under `tmp_path` for tests.

    It holds copies of the real `env.py`, `script.py.mako` and baseline, plus one revision per
    entry of `steps` (generation 2, 3, ...) executing its statements in order.
    """
    location = tmp_path / "migrations"
    versions = location / "versions"
    versions.mkdir(parents=True)
    for name in ("env.py", "script.py.mako"):
        shutil.copyfile(SCRIPT_LOCATION / name, location / name)
    shutil.copyfile(
        SCRIPT_LOCATION / "versions" / "0001_baseline.py", versions / "0001_baseline.py"
    )
    previous = generation_revision(1)
    for generation, statements in enumerate(steps, start=2):
        revision = f"{generation:04d}"
        source = _REVISION.format(
            generation=generation,
            revision=revision,
            down_revision=previous,
            statements=tuple(statements),
        )
        (versions / f"{revision}_step.py").write_text(source, encoding="utf-8")
        previous = revision
    return location
