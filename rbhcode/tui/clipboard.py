
from __future__ import annotations

import base64
import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from rbhcode.attachments import resolve_user_path

Command = list[str]


def _copy_commands() -> list[Command]:
    cmds: list[Command] = []
    if sys.platform == "darwin":
        cmds.append(["pbcopy"])
    if sys.platform == "win32":
        cmds.append(["clip"])
    if os.environ.get("WAYLAND_DISPLAY"):
        cmds.append(["wl-copy"])
    if os.environ.get("DISPLAY"):
        cmds += [["xclip", "-selection", "clipboard", "-in"], ["xsel", "--clipboard", "--input"]]
    cmds += [["termux-clipboard-set"], ["clip.exe"]]
    return cmds


def _paste_commands() -> list[Command]:
    cmds: list[Command] = []
    if sys.platform == "darwin":
        cmds.append(["pbpaste"])
    if sys.platform == "win32":
        cmds.append(["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"])
    if os.environ.get("WAYLAND_DISPLAY"):
        cmds.append(["wl-paste", "--no-newline"])
    if os.environ.get("DISPLAY"):
        cmds += [["xclip", "-selection", "clipboard", "-out"], ["xsel", "--clipboard", "--output"]]
    cmds += [["termux-clipboard-get"], ["powershell.exe", "-NoProfile", "-Command", "Get-Clipboard -Raw"]]
    return cmds


def copy(text: str) -> bool:
    for cmd in _copy_commands():
        if not shutil.which(cmd[0]):
            continue
        try:
            subprocess.run(cmd, input=text.encode("utf-8"), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=3, check=True)
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def paste() -> str | None:
    for cmd in _paste_commands():
        if not shutil.which(cmd[0]):
            continue
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=3, check=True)
        except (OSError, subprocess.SubprocessError):
            continue
        text = proc.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n")
        if cmd[0].startswith("powershell"):
            text = text.removesuffix("\n")
        return text
    return None


_IMAGE_MIMES = ("image/png", "image/jpeg", "image/webp", "image/gif")
_TEXT_TARGETS = {"text/plain", "text/plain;charset=utf-8", "utf8_string", "string", "text"}


@dataclass
class ClipboardContent:
    image: bytes | None = None
    files: list[Path] = field(default_factory=list)
    text: str | None = None

    @property
    def empty(self) -> bool:
        return self.image is None and not self.files and not self.text


def _run(cmd: list[str], timeout: float = 4.0) -> bytes | None:
    if not shutil.which(cmd[0]):
        return None
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def _existing_files(candidates: list[str]) -> list[Path]:
    out: list[Path] = []
    for raw in candidates:
        path = resolve_user_path(raw)
        if path is not None and path.is_file() and path not in out:
            out.append(path)
    return out


def _linux_reader():
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-paste"):
        listing = _run(["wl-paste", "--list-types"])
        if listing is not None:
            return (set(listing.decode("utf-8", "replace").lower().split()),
                    lambda mime: _run(["wl-paste", "--no-newline", "--type", mime], 8.0))
    if os.environ.get("DISPLAY") and shutil.which("xclip"):
        listing = _run(["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"])
        if listing is not None:
            return (set(listing.decode("utf-8", "replace").lower().split()),
                    lambda mime: _run(["xclip", "-selection", "clipboard", "-t", mime, "-o"], 8.0))
    return None


def _read_linux() -> ClipboardContent | None:
    reader = _linux_reader()
    if reader is None:
        return None
    types, get = reader
    if "text/uri-list" in types:
        listing = get("text/uri-list") or b""
        files = _existing_files([ln for ln in listing.decode("utf-8", "replace").splitlines()
                                 if ln.strip() and not ln.startswith("#")])
        if files:
            return ClipboardContent(files=files)
    if not types & _TEXT_TARGETS:
        for mime in _IMAGE_MIMES:
            if mime in types and (data := get(mime)):
                return ClipboardContent(image=data)
    return None


_MAC_PNG = "the clipboard as \u00abclass PNGf\u00bb"
_MAC_FURL = "POSIX path of (the clipboard as \u00abclass furl\u00bb)"


def _read_macos() -> ClipboardContent | None:
    info = _run(["osascript", "-e", "clipboard info"])
    if info is None:
        return None
    kinds = info.decode("utf-8", "replace")
    if "furl" in kinds:
        out = _run(["osascript", "-e", "try", "-e", _MAC_FURL, "-e", "end try"])
        files = _existing_files([out.decode("utf-8", "replace").strip()]) if out else []
        if files:
            return ClipboardContent(files=files)
    has_text = any(k in kinds for k in ("utf8", "ut16", "string", "Unicode text"))
    if "PNGf" in kinds and not has_text:
        data = _run(["pngpaste", "-"], 8.0)
        if data and data.startswith(b"\x89PNG"):
            return ClipboardContent(image=data)
        out = _run(["osascript", "-e", "try", "-e", _MAC_PNG, "-e", "end try"], 8.0)
        match = re.search(rb"PNGf([0-9A-Fa-f]+)", out or b"")
        if match:
            return ClipboardContent(image=bytes.fromhex(match.group(1).decode("ascii")))
    return None


_POWERSHELL = (
    "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
    "$c=[System.Windows.Forms.Clipboard];"
    "function B($s){[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($s))};"
    "if($c::ContainsFileDropList()){'F';$c::GetFileDropList()|ForEach-Object{B $_}}"
    "elseif($c::ContainsText()){'T';B $c::GetText()}"
    "elseif($c::ContainsImage()){'I';$m=New-Object System.IO.MemoryStream;"
    "$c::GetImage().Save($m,[System.Drawing.Imaging.ImageFormat]::Png);[Convert]::ToBase64String($m.ToArray())}"
)


def _read_windows() -> ClipboardContent | None:
    native = sys.platform == "win32"
    exe = "powershell" if native else "powershell.exe"
    if not native and "microsoft" not in platform.uname().release.lower():
        return None
    out = _run([exe, "-NoProfile", "-STA", "-Command", _POWERSHELL], 10.0)
    if not out:
        return None
    lines = out.decode("utf-8", "replace").split()
    if not lines:
        return None
    tag, payload = lines[0], lines[1:]
    try:
        if tag == "I" and payload:
            return ClipboardContent(image=base64.b64decode("".join(payload)))
        if tag == "T" and payload:
            text = base64.b64decode("".join(payload)).decode("utf-8", "replace").replace("\r\n", "\n")
            return ClipboardContent(text=text)
        if tag == "F" and native:
            names = [base64.b64decode(p).decode("utf-8", "replace") for p in payload]
            files = _existing_files(names)
            return ClipboardContent(files=files) if files else None
    except ValueError:
        return None
    return None


def missing_tool_hint() -> str | None:
    if sys.platform in ("darwin", "win32"):
        return None
    wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
    if wayland and not shutil.which("wl-paste"):
        return "Install wl-clipboard to paste images (sudo apt install wl-clipboard)."
    if not wayland and not shutil.which("xclip") and not shutil.which("wl-paste"):
        return "Install xclip to paste images and copied files (sudo apt install xclip)."
    return None


def read() -> ClipboardContent:
    try:
        if sys.platform == "darwin":
            content = _read_macos()
        elif sys.platform == "win32":
            content = _read_windows()
        else:
            content = _read_linux() or _read_windows()
    except Exception:
        content = None
    if content is not None:
        return content
    return ClipboardContent(text=paste())
