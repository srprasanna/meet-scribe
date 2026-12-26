"""What each step of the release workflow may see and do."""

import re
from pathlib import Path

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
    changing = [step for change in changes for step in steps_with(change)]
    assert len(changing) >= 3
    for step in changing:
        first = min(step.index(change) for change in changes if change in step)
        assert "draft" in step[:first] and "exit 1" in step[:first]


def test_the_feed_waits_for_every_build() -> None:
    assert "needs: draft" in jobs()["build"][0]
    assert "needs: [draft, build]" in jobs()["feed"][0]
    assert "always()" not in RELEASE and "continue-on-error" not in RELEASE
    assert steps_with("updater_manifest.py") == [
        step for step in jobs()["feed"][1] if "updater_manifest.py" in step
    ]


def test_an_old_feed_goes_before_new_files_arrive() -> None:
    upload = jobs()["build"][1][position("gh release upload")]
    assert upload.index("latest.json") < upload.index("gh release upload")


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
