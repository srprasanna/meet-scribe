"""Check that finished files have the architecture they are meant for (design D4).

Usage (with `uv run --group build python`):
    scripts/check_arch.py --expect ARCH [--packed] FILE...
    scripts/check_arch.py --expect ARCH [--packed] --tree DIR
    scripts/check_arch.py --expect ARCH --installer-names DIR
    scripts/check_arch.py --sidecar

ARCH is x86_64 or aarch64. Programs and libraries are known by their content, never by their
name. --packed also checks what is inside a PyInstaller file. --sidecar checks every core in
src-tauri/binaries/ against the target in its name. Exits 1 and names each wrong file; finding
nothing to check is an error too, so that a wrong path cannot pass.
"""

import argparse
import importlib
import io
import re
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Protocol

from scribe.system.architecture import file_architecture, read_architecture

SIDECARS = Path(__file__).resolve().parent.parent / "src-tauri" / "binaries"
ARCHITECTURES = ("x86_64", "aarch64")
# NSIS makes it a 32-bit program on every target; it only removes the app.
UNINSTALLER = "uninstall.exe"
# How Tauri writes each architecture in an installer's name.
INSTALLER_WORDS = {
    ".exe": {"x86_64": "x64", "aarch64": "arm64"},
    ".msi": {"x86_64": "x64", "aarch64": "arm64"},
    ".deb": {"x86_64": "amd64", "aarch64": "arm64"},
    ".AppImage": {"x86_64": "amd64", "aarch64": "aarch64"},
}


class Archive(Protocol):
    @property
    def toc(self) -> Mapping[str, object]: ...

    def extract(self, name: str) -> bytes: ...


def open_archive(path: Path) -> Archive | None:
    """PyInstaller's reader for `path`, or None when nothing is packed in it."""
    # Only in the `build` dependency group, which neither the tests nor the type check have.
    readers = importlib.import_module("PyInstaller.archive.readers")
    try:
        return readers.CArchiveReader(str(path))
    except readers.ArchiveReadError:
        return None


class Check:
    def __init__(self) -> None:
        self.checked = 0
        self.problems: list[str] = []

    def compare(self, name: object, found: str | None, expected: str) -> None:
        self.checked += 1
        if found != expected:
            found = found or "no program or library"
            self.problems.append(f"{name}: found {found}, expected {expected}")

    def inside(self, path: Path, archive: Archive, expected: str) -> int:
        count = 0
        for name in archive.toc:
            found = read_architecture(io.BytesIO(archive.extract(name)))
            if found is not None:
                count += 1
                self.compare(f"{path}!{name}", found, expected)
        return count

    def file(self, path: Path, expected: str, packed: bool) -> None:
        try:
            self.compare(path, file_architecture(path), expected)
            archive = open_archive(path) if packed else None
        except OSError as error:
            self.problems.append(f"{path}: {error.strerror or error}")
            return
        if not packed:
            return
        if archive is None:
            self.problems.append(f"{path}: not a PyInstaller file")
        elif not self.inside(path, archive, expected):
            self.problems.append(f"{path}: holds no program or library")

    def tree(self, folder: Path, expected: str, packed: bool) -> None:
        for path in files_in(folder):
            if path.name == UNINSTALLER:
                continue
            found = file_architecture(path)
            if found is None:
                continue
            self.compare(path, found, expected)
            archive = open_archive(path) if packed else None
            if archive is not None:
                self.inside(path, archive, expected)

    def sidecars(self) -> None:
        for path in files_in(SIDECARS):
            target = path.name.removeprefix("scribe-core-")
            self.file(path, target.split("-")[0], packed=True)

    def installer_names(self, folder: Path, expected: str) -> None:
        for path in files_in(folder):
            # Tauri puts installers in `<folder>/<kind>/`, and tools it downloads one level deeper.
            if len(path.relative_to(folder).parts) > 2:
                continue
            words = INSTALLER_WORDS.get(path.suffix)
            if words is None:
                continue
            self.checked += 1
            if not re.search(rf"_{words[expected]}[-_.]", path.name):
                self.problems.append(f"{path}: the name does not state {words[expected]}")


def files_in(folder: Path) -> Iterator[Path]:
    """Every file, without following links: what a link points to is found on its own."""
    for path in sorted(folder.rglob("*")):
        if path.is_file() and not path.is_symlink():
            yield path


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Check the architecture of finished files.")
    parser.add_argument("--expect", choices=ARCHITECTURES)
    parser.add_argument("--packed", action="store_true", help="also look inside PyInstaller files")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--tree", type=Path, metavar="DIR")
    mode.add_argument("--installer-names", type=Path, metavar="DIR")
    mode.add_argument("--sidecar", action="store_true")
    parser.add_argument("files", nargs="*", type=Path, metavar="FILE")
    args = parser.parse_args(argv)
    if bool(args.files) == bool(args.tree or args.installer_names or args.sidecar):
        parser.error("give either files or one of --tree, --installer-names and --sidecar")
    if bool(args.expect) == args.sidecar:
        parser.error("--expect is needed, except with --sidecar, which reads it from the names")

    check = Check()
    if args.sidecar:
        check.sidecars()
    elif args.tree:
        check.tree(args.tree, args.expect, args.packed)
    elif args.installer_names:
        check.installer_names(args.installer_names, args.expect)
    else:
        for path in args.files:
            check.file(path, args.expect, args.packed)

    if not check.checked and not check.problems:
        where = args.tree or args.installer_names or SIDECARS
        check.problems.append(f"{where}: nothing to check")
    if check.problems:
        print("\n".join(check.problems), file=sys.stderr)
        return 1
    count = f"{check.checked} file{'' if check.checked == 1 else 's'} checked"
    print(f"{count}: {args.expect or 'each as its name says'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
