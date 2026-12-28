"""What each step of the release workflow may see and do."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
EXPRESSIONS = {
    "MEET_SCRIBE_MS_CLIENT_ID": "${{ secrets.MEET_SCRIBE_MS_CLIENT_ID }}",
    "MEET_SCRIBE_GOOGLE_CLIENT_ID": "${{ secrets.MEET_SCRIBE_GOOGLE_CLIENT_ID }}",
    "MEET_SCRIBE_GOOGLE_CLIENT_SECRET": "${{ secrets.MEET_SCRIBE_GOOGLE_CLIENT_SECRET }}",
    "MEET_SCRIBE_GOOGLE_VERIFIED": "${{ vars.MEET_SCRIBE_GOOGLE_VERIFIED }}",
}


RELEASE = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")


def jobs(text: str = RELEASE) -> dict[str, tuple[str, list[str]]]:
    """Every job as what stands before its steps, and its steps, without comments. The part before
    the first job is there as "" and has no steps."""
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    head, body = text.split("\njobs:\n", 1)
    parts = re.split(r"^  ([\w-]+):\n", body, flags=re.MULTILINE)
    found: dict[str, tuple[str, list[str]]] = {"": (head, [])}
    for name, job in zip(parts[1::2], parts[2::2], strict=True):
        before, *steps = job.split("\n      - ")
        found[name] = (before, steps)
    return found


def steps_with(text: str) -> list[str]:
    """The steps that hold `text`, which must not stand outside a step."""
    assert not [name for name, (head, _) in jobs().items() if text in head]
    return [step for _, steps in jobs().values() for step in steps if text in step]


def position(text: str) -> int:
    """The number of the only build step that holds `text`."""
    (number,) = [n for n, step in enumerate(jobs()["build"][1]) if text in step]
    return number


def test_only_the_sidecar_build_step_gets_the_registrations() -> None:
    [step] = steps_with("MEET_SCRIBE_")
    assert "pnpm build:sidecar" in step
    for name, expression in EXPRESSIONS.items():
        assert f"\n          {name}: {expression}" in step
    assert step.count("MEET_SCRIBE_") == 2 * len(EXPRESSIONS)


def test_the_signing_key_reaches_the_tauri_build_only() -> None:
    [step] = steps_with("TAURI_SIGNING_")
    assert step.startswith("uses: tauri-apps/tauri-action@v1")
    [step] = steps_with("secrets.AZURE_")
    assert step.startswith("uses: tauri-apps/tauri-action@v1")


def test_tauri_action_only_builds() -> None:
    [step] = steps_with("tauri-apps/tauri-action")
    for name in ("tagName", "releaseId", "releaseDraft", "releaseBody", "GITHUB_TOKEN"):
        assert name not in step


def test_files_are_checked_before_they_are_uploaded() -> None:
    order = [
        position("pnpm build:sidecar"),
        position("check_arch.py --sidecar"),
        position("tauri-apps/tauri-action"),
        position("./.github/actions/check-bundle"),
        position("gh release upload"),
    ]
    assert order == sorted(order)


def test_every_step_that_changes_a_release_checks_for_a_draft() -> None:
    changes = ("gh release upload", "-X POST", "-X PATCH", "-X DELETE", "gh release delete")
    for job in ("build", "feed"):
        for step in jobs()[job][1]:
            for line in range(len(lines := step.splitlines())):
                if any(change in lines[line] for change in changes):
                    # Directly before it, as the release may be published at any time.
                    assert "scripts/check_draft.sh" in lines[line - 1], step
    [step] = [s for s in jobs()["draft"][1] if "-X POST" in s]
    assert step.index("is already published") < step.index("-X POST")


def draft_check(tmp_path: Path, releases: str) -> int:
    """Runs scripts/check_draft.sh for release 7, with a gh that answers `releases`."""
    gh = tmp_path / "gh"
    gh.write_text(f"#!/bin/sh\nprintf '{releases}'\n", encoding="utf-8")
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}
    env |= {"TAG": "v1", "RELEASE_ID": "7", "GITHUB_REPOSITORY": "o/r"}
    script = WORKFLOWS.parents[1] / "scripts" / "check_draft.sh"
    return subprocess.run(["bash", str(script)], env=env, capture_output=True).returncode


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for gh is a shell script")
@pytest.mark.parametrize(
    ("releases", "passes"),
    [
        ("7 true\\n", True),
        ("7 false\\n", False),
        ("7 true\\n8 false\\n", False),  # gh uploads by tag, so it could choose release 8
        ("8 true\\n", False),
        ("", False),
    ],
)
def test_only_this_draft_passes(tmp_path: Path, releases: str, passes: bool) -> None:
    assert (draft_check(tmp_path, releases) == 0) is passes


def test_the_feed_waits_for_every_build() -> None:
    assert "needs: draft" in jobs()["build"][0]
    assert "needs: [draft, build]" in jobs()["feed"][0]
    assert "always()" not in RELEASE and "continue-on-error" not in RELEASE
    assert steps_with("updater_manifest.py") == [
        step for step in jobs()["feed"][1] if "updater_manifest.py" in step
    ]


def test_an_old_feed_goes_before_a_build_can_fail() -> None:
    [remove] = [n for n, step in enumerate(jobs()["build"][1]) if "latest.json" in step]
    assert remove == 1  # directly after the checkout


def test_gh_release_is_told_the_repository() -> None:
    # Outside the checkout it has no other way to know, and GITHUB_REPOSITORY is not one.
    commands = [line.strip() for line in RELEASE.splitlines() if "gh release " in line]
    commands = [line for line in commands if not line.startswith("#")]
    assert len(commands) == 2
    for command in commands:
        assert '--repo "$GITHUB_REPOSITORY"' in command


def test_nothing_publishes() -> None:
    assert not re.search(r"draft=false|release edit|prerelease|make_latest", RELEASE)
    assert "draft=true" in RELEASE


def test_runs_for_one_tag_do_not_overlap() -> None:
    head = jobs()[""][0]
    assert "group: release-${{ github.ref }}" in head and "cancel-in-progress: false" in head


def test_the_four_platforms_and_their_installers() -> None:
    lines = re.findall(r"^ +- \{ (platform: .*) \}$", RELEASE, re.MULTILINE)
    entries = [dict(p.split(": ", 1) for p in re.split(r", (?=\w+: )", line)) for line in lines]
    assert {e["platform"]: (e["arch"], e["installers"]) for e in entries} == {
        "windows-latest": ("x86_64", "nsis msi"),
        "windows-11-arm": ("aarch64", "nsis"),
        "ubuntu-22.04": ("x86_64", "deb appimage"),
        "ubuntu-22.04-arm": ("aarch64", "deb appimage"),
    }
    ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    for e in entries:
        # The same Python as the bundle that CI tested.
        assert re.search(rf"os: {re.escape(e['platform'])}, .*python: {e['python']}[ ,]", ci)
        assert ("tauri.arm64.conf.json" in e["args"]) == (e["platform"] == "windows-11-arm")


def test_ci_builds_without_the_registrations() -> None:
    assert "MEET_SCRIBE_" not in (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
