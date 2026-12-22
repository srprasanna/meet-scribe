"""The release workflow hands the built-in registration values to the sidecar build alone."""

from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
EXPRESSIONS = {
    "MEET_SCRIBE_MS_CLIENT_ID": "${{ secrets.MEET_SCRIBE_MS_CLIENT_ID }}",
    "MEET_SCRIBE_GOOGLE_CLIENT_ID": "${{ secrets.MEET_SCRIBE_GOOGLE_CLIENT_ID }}",
    "MEET_SCRIBE_GOOGLE_CLIENT_SECRET": "${{ secrets.MEET_SCRIBE_GOOGLE_CLIENT_SECRET }}",
    "MEET_SCRIBE_GOOGLE_VERIFIED": "${{ vars.MEET_SCRIBE_GOOGLE_VERIFIED }}",
}


def test_only_the_sidecar_build_step_gets_the_registrations() -> None:
    text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    head, *steps = text.split("\n      - ")
    # Workflow- or job-level env would reach every step; only comments may name them there.
    assert not [
        line for line in head.splitlines() if "MEET_SCRIBE_" in line and not line.startswith("#")
    ]

    [step] = [s for s in steps if "MEET_SCRIBE_" in s]
    assert "pnpm build:sidecar" in step
    for name, expression in EXPRESSIONS.items():
        assert f"\n          {name}: {expression}" in step
    assert step.count("MEET_SCRIBE_") == 2 * len(EXPRESSIONS)


def test_ci_builds_without_the_registrations() -> None:
    assert "MEET_SCRIBE_" not in (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
