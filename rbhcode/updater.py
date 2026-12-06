from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
from rich.console import Console
from rich.markup import escape

from rbhcode import __version__
from rbhcode.config import child_environ, data_dir

REPO = "rarebytehub/rbh-code"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
ASSET_URL = f"https://github.com/{REPO}/releases/download/v{{version}}/{{name}}"
ALLOWED_HOSTS = frozenset({
    "api.github.com",
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})
CHECKSUM_FILE = "SHA256SUMS"
MARKER_FILE = ".managed"
LOCK_FILE = ".update.lock"
CHECK_INTERVAL = 24 * 3600
RETRY_INTERVAL = 24 * 3600
MAX_WHEEL_BYTES = 64 * 1024 * 1024
MAX_CHECKSUM_BYTES = 64 * 1024
INSTALL_TIMEOUT = 900
KEEP_VERSIONS = 3

FAILURES = (httpx.HTTPError, OSError, ValueError)
MANUAL_HELP = (
    "This copy of RBH Code was not set up by the installer, so it cannot update itself.\n"
    "Linux, macOS and WSL: run the installer again (see the README).\n"
    "pipx: pipx install --force {url}"
)


class UpdateError(Exception):
    pass


@dataclass(frozen=True)
class Layout:
    root: Path

    @property
    def versions(self) -> Path:
        return self.root / "versions"

    @property
    def current(self) -> Path:
        return self.root / "current"


@dataclass(frozen=True)
class Outcome:
    kind: str
    version: str

    def message(self) -> str:
        if self.kind == "installed":
            return f"Updated to RBH Code {self.version}. Restart to use it."
        return f"RBH Code {self.version} is available. Run: rbhcode update"


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = re.fullmatch(r"(\d{1,4})\.(\d{1,4})\.(\d{1,4})", text)
    return (int(match[1]), int(match[2]), int(match[3])) if match else None


def wheel_name(version: str) -> str:
    return f"rbhcode-{version}-py3-none-any.whl"


def asset_url(version: str, name: str) -> str:
    return ASSET_URL.format(version=version, name=name)


def managed_layout() -> Layout | None:
    if os.name != "posix":
        return None
    prefix = Path(sys.prefix).resolve()
    versions = prefix.parent
    root = versions.parent
    if parse_version(prefix.name) is None or versions.name != "versions":
        return None
    if not (root / MARKER_FILE).is_file() or not (root / "current").is_symlink():
        return None
    return Layout(root)


def installed_version(layout: Layout) -> tuple[int, int, int]:
    return parse_version(layout.current.resolve().name) or (0, 0, 0)


def _state_file() -> Path:
    return data_dir() / "update.json"


def _read_state() -> dict:
    try:
        with open(_state_file(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_state(state: dict) -> None:
    path = _state_file()
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".update.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(tmp, path)
    except OSError:
        if tmp:
            Path(tmp).unlink(missing_ok=True)


def _timestamp(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _guard(request: httpx.Request) -> None:
    if request.url.scheme != "https" or request.url.host not in ALLOWED_HOSTS:
        raise UpdateError(f"Blocked a request to {request.url.host}")


def _client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(15.0, read=30.0),
        follow_redirects=True,
        max_redirects=4,
        headers={"User-Agent": f"rbhcode/{__version__}"},
        event_hooks={"request": [_guard]},
    )


def fetch_latest_version(client: httpx.Client) -> str:
    response = client.get(API_URL, headers={"Accept": "application/vnd.github+json"})
    response.raise_for_status()
    data = response.json()
    tag = data.get("tag_name") if isinstance(data, dict) else None
    version = tag[1:] if isinstance(tag, str) and tag.startswith("v") else ""
    if parse_version(version) is None:
        raise UpdateError("The latest release has an unexpected version tag")
    return version


def _latest_version(force: bool) -> str:
    state = _read_state()
    cached = state.get("latest")
    fresh = time.time() - _timestamp(state.get("checked")) < CHECK_INTERVAL
    if not force and fresh and isinstance(cached, str) and parse_version(cached):
        return cached
    with _client() as client:
        latest = fetch_latest_version(client)
    state.update(checked=time.time(), latest=latest)
    _write_state(state)
    return latest


def _download(client: httpx.Client, url: str, dest: Path, limit: int) -> None:
    with client.stream("GET", url) as response:
        response.raise_for_status()
        size = 0
        with open(dest, "wb") as f:
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > limit:
                    raise UpdateError("A download is larger than expected")
                f.write(chunk)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def expected_hash(sums: str, name: str) -> str:
    found = []
    for line in sums.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].removeprefix("*") == name:
            found.append(parts[0].lower())
    if len(found) != 1 or not re.fullmatch(r"[0-9a-f]{64}", found[0]):
        raise UpdateError(f"{CHECKSUM_FILE} has no valid checksum for {name}")
    return found[0]


def _fetch_verified_wheel(version: str, directory: Path) -> Path:
    name = wheel_name(version)
    sums = directory / CHECKSUM_FILE
    wheel = directory / name
    with _client() as client:
        _download(client, asset_url(version, CHECKSUM_FILE), sums, MAX_CHECKSUM_BYTES)
        _download(client, asset_url(version, name), wheel, MAX_WHEEL_BYTES)
    expected = expected_hash(sums.read_text(encoding="utf-8"), name)
    if not hmac.compare_digest(expected, _sha256(wheel)):
        raise UpdateError("The download does not match its checksum, so nothing was installed")
    return wheel


def _run(cmd: list[str]) -> str:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=INSTALL_TIMEOUT, env=child_environ())
    except (OSError, subprocess.TimeoutExpired) as e:
        raise UpdateError(f"{Path(cmd[0]).name} failed: {e}") from e
    if proc.returncode != 0:
        detail = "\n".join((proc.stderr or proc.stdout).strip().splitlines()[-8:])
        raise UpdateError(f"{Path(cmd[0]).name} failed: {detail[-800:] or 'no output'}")
    return proc.stdout


@contextmanager
def _locked(root: Path) -> Iterator[None]:
    import fcntl

    fd = os.open(root / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise UpdateError("Another update is already running") from None
        yield
    finally:
        os.close(fd)


def _activate(layout: Layout, version: str) -> None:
    link = layout.root / f".current-{os.getpid()}"
    link.unlink(missing_ok=True)
    os.symlink(Path("versions") / version, link)
    os.replace(link, layout.current)


def _install(layout: Layout, version: str, wheel: Path) -> None:
    target = layout.versions / version
    shutil.rmtree(target, ignore_errors=True)
    try:
        _run([sys.executable, "-I", "-m", "venv", str(target)])
        python = str(target / "bin" / "python")
        _run([python, "-I", "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
              "--no-input", str(wheel)])
        reported = _run([python, "-I", "-m", "rbhcode", "--version"]).split()[:3]
        if reported != ["RBH", "Code", version]:
            raise UpdateError(f"The new install reports '{' '.join(reported) or 'nothing'}' instead of {version}")
        if not os.access(target / "bin" / "rbhcode", os.X_OK):
            raise UpdateError("The new install has no rbhcode command")
        _run([python, "-I", "-c", "import rbhcode.tui.app, rbhcode.server.api"])
        _activate(layout, version)
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise


def _prune(layout: Layout) -> None:
    entries = sorted(
        (p for p in layout.versions.iterdir() if p.is_dir() and parse_version(p.name)),
        key=lambda p: parse_version(p.name) or (0, 0, 0),
        reverse=True,
    )
    keep = set(entries[:KEEP_VERSIONS]) | {layout.current.resolve(), Path(sys.prefix).resolve()}
    for path in entries:
        if path not in keep:
            shutil.rmtree(path, ignore_errors=True)


def _remove_stale(layout: Layout) -> None:
    for path in layout.root.glob(".download-*"):
        shutil.rmtree(path, ignore_errors=True)
    for path in layout.root.glob(".current-*"):
        path.unlink(missing_ok=True)


def _install_latest(layout: Layout, version: str) -> bool:
    with _locked(layout.root):
        _remove_stale(layout)
        if (parse_version(version) or (0, 0, 0)) <= installed_version(layout):
            return False
        with tempfile.TemporaryDirectory(dir=layout.root, prefix=".download-") as tmp:
            wheel = _fetch_verified_wheel(version, Path(tmp))
            _install(layout, version, wheel)
        _prune(layout)
    return True


def _recently_failed(state: dict, version: str) -> bool:
    failed = state.get("failed")
    return (isinstance(failed, dict) and failed.get("version") == version
            and time.time() - _timestamp(failed.get("at")) < RETRY_INTERVAL)


def check_and_update(mode: str, *, force: bool = False) -> Outcome | None:
    running = parse_version(__version__)
    if running is None or mode == "off":
        return None
    layout = managed_layout()
    latest = _latest_version(force)
    newest = max(running, installed_version(layout)) if layout else running
    if (parse_version(latest) or (0, 0, 0)) <= newest:
        return None
    if layout is None or mode != "install":
        return Outcome("available", latest)
    state = _read_state()
    if not force and _recently_failed(state, latest):
        return Outcome("available", latest)
    try:
        installed = _install_latest(layout, latest)
    except (UpdateError, *FAILURES):
        if force:
            raise
        _write_state({**state, "failed": {"version": latest, "at": time.time()}})
        return Outcome("available", latest)
    if state.pop("failed", None) is not None:
        _write_state(state)
    return Outcome("installed", latest) if installed else None


def start_background(mode: str, notify: Callable[[Outcome], None]) -> None:
    if mode == "off":
        return

    def work() -> None:
        try:
            outcome = check_and_update(mode)
            if outcome is not None:
                notify(outcome)
        except Exception:
            pass

    threading.Thread(target=work, name="rbhcode-update", daemon=True).start()


def _describe(error: Exception) -> str:
    return (str(error).splitlines() or [type(error).__name__])[0]


def update_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="rbhcode update", description="Update RBH Code to the latest release.")
    parser.add_argument("--check", action="store_true", help="Only check for a newer version; install nothing")
    args = parser.parse_args(argv)
    console = Console(highlight=False)
    try:
        outcome = check_and_update("notify" if args.check else "install", force=True)
    except (UpdateError, *FAILURES) as e:
        console.print(f"[bold red]Error:[/] {escape(_describe(e))}")
        return 1
    if outcome is None:
        console.print(f"RBH Code {__version__} is up to date.")
    elif outcome.kind == "installed" or args.check:
        console.print(escape(outcome.message()))
    else:
        url = asset_url(outcome.version, wheel_name(outcome.version))
        console.print(f"RBH Code {outcome.version} is available.")
        console.print(escape(MANUAL_HELP.format(url=url)))
    return 0
