"""Try real updates on a Windows ARM64 computer, with a local feed and a throwaway key.

Usage (from the project folder, after `uv sync`):
    uv run --group build python scripts/try_update.py build    # four builds; takes a while
    uv run --group build python scripts/try_update.py try arm64
    uv run --group build python scripts/try_update.py try x64
    uv run --group build python scripts/try_update.py clean

`build` makes this version and the next one, for ARM64 and for x64, from the last commit. It can
be run again after a failure, and keeps what is finished. `try` installs the older one, serves the
feed while you update inside the app, then checks that only files for that architecture are
installed. Everything is kept in one folder in your home folder; the project folder is not changed.
The throwaway keys sign nothing that is released, and `clean` deletes them. Uninstall Meet Scribe
before `try`: all builds use the same folder.
"""

import argparse
import functools
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = Path.home() / "ms-update-test"
PORT = 47615
SERVER = f"http://127.0.0.1:{PORT}"
REPO = "srprasanna/meet-scribe"
X64_TOOLS = "Microsoft.VisualStudio.Component.VC.Tools.x86.x64"


@dataclass(frozen=True)
class Build:
    arch: str
    """As in file names; `rust` is Rust's and uv's name for it."""
    rust: str
    configs: tuple[str, ...] = ()

    @property
    def triple(self) -> str:
        return f"{self.rust}-pc-windows-msvc"

    @property
    def python(self) -> str:
        # Exactly the one that runs this: "3.15" is also satisfied by an alpha installed long ago.
        return f"cpython-{platform.python_version()}-windows-{self.rust}-none"

    def installer(self, version: str) -> str:
        return f"Meet.Scribe_{version}_{self.arch}-setup.exe"


BUILDS = {
    "arm64": Build("arm64", "aarch64", ("src-tauri/tauri.arm64.conf.json",)),
    "x64": Build("x64", "x86_64"),
}


def versions() -> tuple[str, str]:
    """The version of the project and the next one."""
    config = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    major, minor, patch = config["version"].split(".")
    return config["version"], f"{major}.{minor}.{int(patch) + 1}"


def is_built(files: Path, item: Build) -> bool:
    names = [item.installer(version) for version in versions()]
    return all((files / f"{name}{ending}").exists() for name in names for ending in ("", ".sig"))


def set_version(copy: Path, version: str) -> None:
    """Changes every place that tests/test_versions.py compares."""
    for name, pattern in (
        ("src/scribe/__init__.py", r'(?m)^(__version__ = ")[^"]+'),
        ("pyproject.toml", r'(?m)^(version = ")[^"]+'),
        ("src-tauri/tauri.conf.json", r'(?m)^(  "version": ")[^"]+'),
    ):
        path = copy / name
        text, count = re.subn(pattern, rf"\g<1>{version}", path.read_text(encoding="utf-8"))
        if count != 1:
            raise SystemExit(f"{name}: expected one version, found {count}")
        path.write_text(text, encoding="utf-8")


def updater_config(public_key: str) -> dict[str, object]:
    """Points the updater at the local feed. Plain HTTP is refused without the last option."""
    return {
        "bundle": {"createUpdaterArtifacts": True},
        "plugins": {
            "updater": {
                "pubkey": public_key,
                "endpoints": [f"{SERVER}/latest.json"],
                "dangerousInsecureTransportProtocol": True,
            }
        },
    }


def run(*args: str | Path, cwd: Path = ROOT, env: dict[str, str] | None = None) -> None:
    # pnpm is a .cmd file on Windows, which is only found by its full name.
    program = shutil.which(str(args[0]))
    if program is None:
        raise SystemExit(f"{args[0]} is not on PATH")
    done = subprocess.run([program, *map(str, args[1:])], cwd=cwd, env=env)
    if done.returncode != 0:
        # Without the arguments, as one of them is the key's password.
        raise SystemExit(f"{args[0]} {args[1]} failed with exit code {done.returncode}")


def put_this_uv_first() -> None:
    """`uv run` says in UV which uv it is. PATH can have an older one first, which does not know
    the newest versions of Python, and pnpm's scripts look there too."""
    if "UV" in os.environ:
        folder = str(Path(os.environ["UV"]).parent)
        os.environ["PATH"] = os.pathsep.join([folder, os.environ["PATH"]])


def check_tools() -> None:
    """The x64 builds need x64 C++ tools too. Finding out now saves half an hour."""
    vswhere = Path(os.environ["PROGRAMFILES(X86)"], "Microsoft Visual Studio/Installer/vswhere.exe")
    found = subprocess.run(
        [vswhere, "-products", "*", "-requires", X64_TOOLS, "-property", "installationPath"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    if not found:
        raise SystemExit(
            "The x64 C++ tools are missing. In Visual Studio Installer choose Modify > Individual "
            f"components > C++ x64/x86 build tools ({X64_TOOLS}), then run this again."
        )


def build() -> None:
    put_this_uv_first()
    print(f"Using {shutil.which('uv')}", flush=True)
    run("uv", "--version")
    check_tools()
    files = WORK / "files"
    files.mkdir(parents=True, exist_ok=True)
    for item in BUILDS.values():
        if is_built(files, item):
            print(f"{item.arch} is built already")
            continue
        # A key for each architecture, so that the other's finished builds stay valid.
        key, password = WORK / f"throwaway-{item.arch}.key", secrets.token_hex(16)
        run("pnpm", "tauri", "signer", "generate", "--ci", "--force", "-p", password, "-w", key)
        config = updater_config(Path(f"{key}.pub").read_text(encoding="utf-8").strip())
        copy = WORK / item.arch
        if copy.exists():
            shutil.rmtree(copy)  # left by a build that failed
        run("git", "worktree", "prune")
        run("rustup", "toolchain", "install", f"stable-{item.triple}", "--force-non-host")
        run("uv", "python", "install", item.python)
        run("git", "worktree", "add", "--detach", copy, "HEAD")
        (copy / "src-tauri" / "tauri.update-test.conf.json").write_text(
            json.dumps(config), encoding="utf-8"
        )
        env = {name: value for name, value in os.environ.items() if name != "VIRTUAL_ENV"} | {
            "UV_PYTHON": item.python,
            "RUSTUP_TOOLCHAIN": f"stable-{item.triple}",
            "TAURI_SIGNING_PRIVATE_KEY": key.read_text(encoding="utf-8").strip(),
            "TAURI_SIGNING_PRIVATE_KEY_PASSWORD": password,
        }
        run("pnpm", "install", "--frozen-lockfile", cwd=copy, env=env)
        for version in versions():
            print(f"\n=== {item.arch} {version} ===", flush=True)
            set_version(copy, version)
            configs = (*item.configs, "src-tauri/tauri.update-test.conf.json")
            options = [part for name in configs for part in ("--config", name)]
            target = ("--target", item.triple, "--bundles", "nsis")
            run("pnpm", "build", *target, *options, cwd=copy, env=env)
            made = copy / "src-tauri" / "target" / item.triple / "release" / "bundle" / "nsis"
            name = item.installer(version)
            for ending in ("", ".sig"):
                source = made / f"{name.replace('.', ' ', 1)}{ending}"  # "Meet Scribe_..."
                shutil.copy2(source, WORK / "files" / f"{name}{ending}")
    write_feed(WORK, versions()[1])
    print("\nDone. Uninstall Meet Scribe, then run `try arm64` and `try x64`.")


def write_feed(work: Path, version: str) -> None:
    """The release's own script makes the feed, for all four platforms. The files that are not
    built here have a signature that is not valid, so installing one of them would fail."""
    endings = ("x64-setup.exe", "arm64-setup.exe", "x64_en-US.msi", "amd64.deb", "arm64.deb")
    endings += ("amd64.AppImage", "aarch64.AppImage")
    names = [f"Meet.Scribe_{version}_{ending}" for ending in endings]
    signatures = work / "signatures"
    signatures.mkdir(exist_ok=True)
    for name in names:
        real = work / "files" / f"{name}.sig"
        signature = real.read_bytes() if real.exists() else b"placeholder"
        (signatures / f"{name}.sig").write_bytes(signature)
    assets = [{"name": name, "id": number} for number, name in enumerate(names)]
    (work / "assets.json").write_text(json.dumps(assets), encoding="utf-8")
    (work / "notes.md").write_text("A local update test.\n", encoding="utf-8")
    feed = work / "files" / "latest.json"
    paths = {"--assets": "assets.json", "--signatures": "signatures", "--notes": "notes.md"}
    options = [str(part) for name, path in paths.items() for part in (name, work / path)]
    script = ROOT / "scripts" / "updater_manifest.py"
    options += ["--repo", REPO, "--version", version, "--out", str(feed)]
    subprocess.run([sys.executable, script, *options], check=True)
    manifest = json.loads(feed.read_text(encoding="utf-8"))
    for entry in manifest["platforms"].values():
        entry["url"] = f"{SERVER}/{names[int(entry['url'].rsplit('/', 1)[1])]}"
    feed.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


class Handler(SimpleHTTPRequestHandler):
    """Serves the feed and the installers, and remembers what was asked for."""

    asked: list[str]

    def __init__(self, asked: list[str], *args: object, **kwargs: object) -> None:
        self.asked = asked
        super().__init__(*args, **kwargs)  # pyright: ignore[reportArgumentType]

    def do_GET(self) -> None:
        self.asked.append(self.path.lstrip("/"))
        super().do_GET()

    def log_message(self, format: str, *args: object) -> None:
        print(f"  feed server: {self.path}")


def serve(folder: Path, port: int = PORT) -> tuple[ThreadingHTTPServer, list[str]]:
    asked: list[str] = []
    handler = functools.partial(Handler, asked, directory=str(folder))
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, asked


def powershell(command: str, path: Path) -> str:
    """`command` finds the path in $env:TARGET, so nothing in it needs quoting."""
    return subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        env={**os.environ, "TARGET": str(path)},
        capture_output=True,
        text=True,
    ).stdout.strip()


def installed_version(app: Path) -> str:
    return powershell("(Get-Item -LiteralPath $env:TARGET).VersionInfo.ProductVersion", app)


def core_is_running(core: Path) -> bool:
    command = "@(Get-Process scribe-core -ErrorAction Ignore | ? Path -eq $env:TARGET).Count"
    return powershell(command, core) not in ("", "0")


def wait_for(what: str, true: Callable[[], bool], minutes: float) -> None:
    deadline = time.monotonic() + minutes * 60
    while not true():
        if time.monotonic() > deadline:
            raise SystemExit(f"FAILED: {what} did not happen within {minutes:g} minutes")
        time.sleep(2)


def check_files(folder: Path, item: Build) -> None:
    script = ROOT / "scripts" / "check_arch.py"
    options = ["--expect", item.rust, "--packed", "--tree", str(folder)]
    if subprocess.run([sys.executable, script, *options]).returncode != 0:
        raise SystemExit("FAILED: files for another architecture are installed")


def try_update(item: Build) -> None:
    old, new = versions()
    folder = Path(os.environ["LOCALAPPDATA"], "Meet Scribe")
    app, core = folder / "meet-scribe.exe", folder / "scribe-core.exe"
    if folder.exists():
        raise SystemExit(f"Quit Meet Scribe and uninstall it first ({folder} exists).")
    installer = WORK / "files" / item.installer(old)
    if not (WORK / "files" / "latest.json").exists():
        raise SystemExit("Run `build` first.")
    server, asked = serve(WORK / "files")
    try:
        print(f"Installing {item.arch} {old}")
        subprocess.run([installer, "/S"], check=True)
        if installed_version(app) != old:
            raise SystemExit(f"FAILED: {old} was not installed")
        check_files(folder, item)
        subprocess.Popen([app])
        print(
            f"\nIn Meet Scribe, open Updates, choose Check for updates, then Install.\n"
            f"It should offer {new}. Waiting for up to 15 minutes..."
        )
        wait_for(f"the update to {new}", lambda: installed_version(app) == new, 15)
        wait_for("the start of the new version", lambda: core_is_running(core), 3)
    finally:
        server.shutdown()
    downloaded = {name for name in asked if name != "latest.json"}
    if downloaded != {item.installer(new)}:
        raise SystemExit(f"FAILED: the app downloaded {sorted(downloaded)}")
    check_files(folder, item)
    print(f"\nPASSED: {item.arch} {old} updated to {new}, started, and has only its own files.")
    print("Look at the window and at Diagnostics, then quit Meet Scribe and uninstall it.")


def clean() -> None:
    if WORK.exists():
        shutil.rmtree(WORK)
    run("git", "worktree", "prune")
    print(f"Deleted {WORK}, with the throwaway keys.")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Try real updates with a local feed.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("build")
    commands.add_parser("try").add_argument("arch", choices=list(BUILDS))
    commands.add_parser("clean")
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        parser.error("this test installs Windows builds, so it runs on Windows only")
    if args.command == "build":
        build()
    elif args.command == "try":
        try_update(BUILDS[args.arch])
    else:
        clean()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
