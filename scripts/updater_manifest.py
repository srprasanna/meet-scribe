"""Write latest.json, the update feed, from the files of a release (design D6).

Usage:
    scripts/updater_manifest.py --assets assets.json --signatures DIR --repo OWNER/NAME \\
        --version X.Y.Z --notes FILE --out latest.json

assets.json is the release's list of files as GitHub gives it (`name` and `id` are read), and DIR
holds its .sig files under their names. Exits 1, writing nothing, unless every installer is there
and signed: a feed without one of them would leave its users without updates, or offer them another
installer's, and say nothing.
"""

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

FEED = "latest.json"
# How each installer's name ends, its platform, its type, and whether it is the platform's general
# entry too. The updater looks for `{platform}-{type}` first, then for `{platform}`.
INSTALLERS = (
    ("_x64-setup.exe", "windows-x86_64", "nsis", True),
    ("_x64_en-US.msi", "windows-x86_64", "msi", False),
    ("_arm64-setup.exe", "windows-aarch64", "nsis", True),
    ("_amd64.AppImage", "linux-x86_64", "appimage", True),
    ("_amd64.deb", "linux-x86_64", "deb", False),
    ("_aarch64.AppImage", "linux-aarch64", "appimage", True),
    ("_arm64.deb", "linux-aarch64", "deb", False),
)


@dataclass(frozen=True)
class ReleaseFile:
    name: str
    """As GitHub stores it, for example `Meet.Scribe_0.1.0_x64-setup.exe`."""
    id: int


class ManifestError(ValueError):
    """The files cannot make a complete feed."""


def build_manifest(
    files: Sequence[ReleaseFile],
    signatures: Mapping[str, str],
    *,
    repo: str,
    version: str,
    notes: str,
    pub_date: str,
) -> dict[str, object]:
    """The feed. `signatures` are by the signed file's name, and are kept as they are."""
    platforms: dict[str, dict[str, str]] = {}
    remaining = [f for f in files if f.name != FEED and not f.name.endswith(".sig")]
    for ending, platform, installer, general in INSTALLERS:
        for file in [f for f in remaining if f.name.endswith(f"_{version}{ending}")]:
            remaining.remove(file)
            key = f"{platform}-{installer}"
            if key in platforms:
                raise ManifestError(f"{file.name}: there is another file for {key}")
            signature = signatures.get(file.name, "")
            if not signature.strip():
                raise ManifestError(f"{file.name}: no signature, needed for {platform}")
            platforms[key] = {
                "signature": signature,
                # Stays valid when the draft is published.
                "url": f"https://api.github.com/repos/{repo}/releases/assets/{file.id}",
            }
            if general:
                platforms[platform] = platforms[key]
    if remaining:
        names = ", ".join(file.name for file in remaining)
        raise ManifestError(f"Not an installer of version {version}: {names}")
    missing = [f"{p}-{kind}" for _, p, kind, _ in INSTALLERS if f"{p}-{kind}" not in platforms]
    if missing:
        raise ManifestError(f"No update file for {', '.join(missing)}")
    return {"version": version, "notes": notes, "pub_date": pub_date, "platforms": platforms}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Write the update feed of a release.")
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--signatures", type=Path, required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--notes", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    assets = json.loads(args.assets.read_text(encoding="utf-8"))
    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    try:
        manifest = build_manifest(
            [ReleaseFile(asset["name"], asset["id"]) for asset in assets],
            # Bytes, so that line endings are not changed.
            {
                p.name.removesuffix(".sig"): p.read_bytes().decode()
                for p in args.signatures.iterdir()
            },
            repo=args.repo,
            version=args.version,
            notes=args.notes.read_text(encoding="utf-8").strip(),
            pub_date=now,
        )
    except ManifestError as error:
        print(error, file=sys.stderr)
        return 1
    args.out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
