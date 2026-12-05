
from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import shlex
import shutil
import stat
import struct
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from rbhcode.config import data_dir

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_TEXT_BYTES = 100_000
MAX_ATTACHMENTS = 10
# Never decode very large images (decompression bomb).
MAX_PIXELS = 100_000_000
NOTE_OPEN, NOTE_CLOSE = "<rbh-note>", "</rbh-note>"
_TAGGED_NOTES = re.compile(rf"\A(?:{re.escape(NOTE_OPEN)}.*?{re.escape(NOTE_CLOSE)}\n*)+", re.S)

FILES_HEADER = "Attached files:"
MENTIONS_HEADER = "Contents of the referenced files:"

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
_EXT_FOR = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}


class AttachmentError(Exception):
    pass


@dataclass(frozen=True)
class Attachment:
    kind: str
    path: str
    name: str
    size: int
    media_type: str = ""
    width: int = 0
    height: int = 0

    @property
    def is_image(self) -> bool:
        return self.kind == "image"

    @property
    def dimensions(self) -> str:
        return f"{self.width}×{self.height}" if self.width and self.height else ""

    def describe(self) -> str:
        parts = [p for p in (self.dimensions, human_size(self.size)) if p]
        return " · ".join(parts)

    def ref(self) -> dict[str, Any]:
        return {"path": self.path, "media_type": self.media_type, "name": self.name,
                "width": self.width, "height": self.height, "size": self.size}


def human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB" if n >= 10 * 1024 else f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def sniff_image(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


_JPEG_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def image_size(data: bytes, media_type: str | None = None) -> tuple[int, int] | None:
    media_type = media_type or sniff_image(data)
    try:
        if media_type == "image/png":
            w, h = struct.unpack(">II", data[16:24])
        elif media_type == "image/gif":
            w, h = struct.unpack("<HH", data[6:10])
        elif media_type == "image/webp":
            kind = data[12:16]
            if kind == b"VP8 ":
                w, h = struct.unpack("<HH", data[26:30])
                w, h = w & 0x3FFF, h & 0x3FFF
            elif kind == b"VP8L":
                bits = int.from_bytes(data[21:25], "little")
                w, h = (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            elif kind == b"VP8X":
                w = int.from_bytes(data[24:27], "little") + 1
                h = int.from_bytes(data[27:30], "little") + 1
            else:
                return None
        elif media_type == "image/jpeg":
            i, n = 2, len(data)
            while i + 9 < n:
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker == 0xFF:
                    i += 1
                    continue
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                if marker in _JPEG_SOF:
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    break
                (length,) = struct.unpack(">H", data[i + 2:i + 4])
                i += 2 + length
            else:
                return None
        else:
            return None
    except (struct.error, IndexError):
        return None
    return (w, h) if w > 0 and h > 0 else None


def estimate_image_tokens(ref: dict[str, Any]) -> int:
    w, h = int(ref.get("width") or 0), int(ref.get("height") or 0)
    return max(85, min(1600, (w * h) // 750)) if w and h else 1200


def _shrink(data: bytes) -> bytes | None:
    try:
        from PIL import Image
    except ImportError:
        return None
    dims = image_size(data)
    if dims is not None and dims[0] * dims[1] > MAX_PIXELS:
        return None
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        keep_jpeg = sniff_image(data) == "image/jpeg"
        has_alpha = img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info

        def encode(edge: int, fmt: str) -> bytes:
            work = img.copy()
            work.thumbnail((edge, edge))
            buf = io.BytesIO()
            if fmt == "JPEG":
                work.convert("RGB").save(buf, "JPEG", quality=88, optimize=True)
            else:
                work.convert("RGBA" if has_alpha else "RGB").save(buf, "PNG", optimize=True)
            return buf.getvalue()

        for edge in (1568, 1200, 900):
            out = encode(edge, "JPEG" if keep_jpeg else "PNG")
            if len(out) <= MAX_IMAGE_BYTES:
                return out
        if not has_alpha or keep_jpeg:
            for edge in (1568, 1200, 900, 600):
                out = encode(edge, "JPEG")
                if len(out) <= MAX_IMAGE_BYTES:
                    return out
    except Exception:
        return None
    return None


def attachments_dir(create: bool = True) -> Path:
    d = data_dir() / "attachments"
    if create:
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


def store_image(data: bytes, name: str | None = None) -> Attachment:
    media_type = sniff_image(data)
    if media_type is None:
        raise AttachmentError("That is not a PNG, JPEG, GIF or WebP image.")
    if len(data) > MAX_IMAGE_BYTES:
        smaller = _shrink(data)
        if smaller is None:
            raise AttachmentError(
                f"The image is {human_size(len(data))}; the limit is {human_size(MAX_IMAGE_BYTES)}. "
                "Install Pillow (pip install pillow) to have large images shrunk automatically."
            )
        data = smaller
        media_type = sniff_image(data) or media_type
    digest = hashlib.sha256(data).hexdigest()[:20]
    path = attachments_dir() / f"{digest}.{_EXT_FOR[media_type]}"
    if not path.exists():
        tmp = path.with_name(f".{digest}.{os.getpid()}.{threading.get_ident()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    else:
        os.utime(path)
    size = image_size(data, media_type) or (0, 0)
    label = name or f"pasted-{time.strftime('%H%M%S')}.{_EXT_FOR[media_type]}"
    return Attachment("image", str(path), label, len(data), media_type, size[0], size[1])


# Regular files only, size capped, and a link swapped in after the path check is never followed.
def read_image_file(path: Path) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError as e:
        raise AttachmentError(f"Could not open '{path.name}': {e.strerror or e}") from e
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise AttachmentError(f"'{path.name}' is not a regular file.")
        if st.st_size > MAX_SOURCE_BYTES:
            raise AttachmentError(f"'{path.name}' is too large to open as an image ({human_size(st.st_size)}).")
        data = f.read(MAX_SOURCE_BYTES + 1)
    if len(data) > MAX_SOURCE_BYTES:
        raise AttachmentError(f"'{path.name}' is too large to open as an image.")
    return data


def add_path(path: str | Path) -> Attachment:
    p = Path(path).expanduser()
    try:
        p = p.resolve()
        if not p.is_file():
            raise AttachmentError(f"'{p.name or p}' is not a file.")
        size = p.stat().st_size
        if size > MAX_SOURCE_BYTES:
            raise AttachmentError(f"'{p.name}' is too large to attach ({human_size(size)}).")
        with p.open("rb") as f:
            head = f.read(8192)
            if sniff_image(head) is not None:
                return store_image(head + f.read(), p.name)
    except OSError as e:
        raise AttachmentError(f"Could not read '{p.name}': {e.strerror or e}") from e
    if size > MAX_TEXT_BYTES:
        raise AttachmentError(
            f"'{p.name}' is {size // 1000} KB; text files up to {MAX_TEXT_BYTES // 1000} KB can be "
            "attached. For larger files inside the project, mention them with @path instead."
        )
    if b"\0" in head:
        raise AttachmentError(
            f"'{p.name}' is a binary file (zip, pdf, ...). Only images and text files can be attached. "
            "Put it in the project folder and mention it with @path instead."
        )
    return Attachment("file", str(p), p.name, size)


def is_image_file(path: str | Path) -> bool:
    try:
        with Path(path).expanduser().open("rb") as f:
            return sniff_image(f.read(64)) is not None
    except OSError:
        return False


def add_image_path(path: str | Path) -> Attachment:
    p = Path(path).expanduser()
    if not is_image_file(p):
        raise AttachmentError(f"'{p.name or p}' is not an image. Only png, jpg, gif and webp images can be uploaded.")
    return add_path(p)


_WINDOWS_PATH = re.compile(r"""^\s*["']?[A-Za-z]:[\\/]""")


def _windows_to_wsl(raw: str) -> str:
    if os.name == "nt" or not _WINDOWS_PATH.match(raw):
        return raw
    m = re.match(r"^\s*[\"']?([A-Za-z]):[\\/](.*)$", raw)
    if not m:
        return raw
    rest = m.group(2).replace("\\", "/").rstrip("\"'")
    mounted = Path("/mnt") / m.group(1).lower() / rest
    return str(mounted) if mounted.parent.exists() else raw


def _strip_quotes(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        return s[1:-1]
    return s


def resolve_user_path(text: str, base: Path | None = None) -> Path | None:
    text = _strip_quotes(text)
    if not text:
        return None
    if text.startswith("file://"):
        parsed = urlparse(text)
        if parsed.netloc not in ("", "localhost"):
            return None
        raw = unquote(parsed.path)
        if re.match(r"^/[A-Za-z]:", raw):
            raw = raw[1:]
    else:
        raw = text
        if "\\ " in raw and not _WINDOWS_PATH.match(raw):
            raw = re.sub(r"\\(.)", r"\1", raw)
    raw = _windows_to_wsl(raw)
    path = Path(raw).expanduser()
    if not (path.is_absolute() or _WINDOWS_PATH.match(raw)):
        if base is None:
            return None
        path = base / path
    return path


def _split_pasted(text: str) -> list[str]:
    if "\n" in text.strip():
        return [ln for ln in (ln.strip() for ln in text.splitlines()) if ln]
    if "file://" in text:
        return text.split()
    try:
        return shlex.split(text, posix=not _WINDOWS_PATH.match(text))
    except ValueError:
        return [text]


def parse_dropped_paths(text: str) -> list[Path]:
    text = text.strip()
    if not text or len(text) > 8192:
        return []
    whole = resolve_user_path(text)
    if whole is not None and "\n" not in text and whole.is_file():
        return [whole]
    paths: list[Path] = []
    for token in _split_pasted(text):
        path = resolve_user_path(token)
        if path is None or not path.is_file():
            return []
        paths.append(path)
    return paths


@lru_cache(maxsize=24)
def _encoded(path: str, mtime_ns: int, size: int) -> tuple[str, str] | None:
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    media_type = sniff_image(data)
    if media_type is None:
        return None
    return media_type, base64.b64encode(data).decode("ascii")


def _in_store(path: str) -> bool:
    try:
        return Path(path).resolve().is_relative_to(attachments_dir(create=False).resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def load_image(ref: dict[str, Any]) -> tuple[str, str] | None:
    # Only read images from the private store, never a path taken from a chat file.
    try:
        path = str(ref["path"])
        if not _in_store(path):
            return None
        st = os.stat(path)
    except (OSError, KeyError):
        return None
    return _encoded(path, st.st_mtime_ns, st.st_size)


def image_placeholder(ref: dict[str, Any]) -> str:
    return f"[image unavailable: {ref.get('name') or 'image'}]"


def expand_attachments(prompt: str, attachments: list[Attachment] | tuple[Attachment, ...],
                       workspace: Path | None = None) -> tuple[str, list[dict[str, Any]], list[str]]:
    images: list[dict[str, Any]] = []
    blocks: list[str] = []
    warnings: list[str] = []
    for att in attachments:
        if att.is_image:
            images.append(att.ref())
            continue
        path = Path(att.path)
        try:
            data = path.read_bytes()
        except OSError as e:
            warnings.append(f"Could not read {att.name}: {e.strerror or e}")
            continue
        if len(data) > MAX_TEXT_BYTES or b"\0" in data[:8192]:
            warnings.append(f"{att.name} changed since it was attached and can no longer be sent.")
            continue
        shown = str(path)
        if workspace is not None:
            try:
                shown = str(path.relative_to(workspace))
            except ValueError:
                pass
        blocks.append(f'<file path="{shown}">\n{data.decode("utf-8", errors="replace")}\n</file>')
    if blocks:
        prompt = (prompt + "\n\n" if prompt else "") + f"{FILES_HEADER}\n\n" + "\n\n".join(blocks)
    return prompt, images, warnings


def history_attachments(content: str, images: list[dict[str, Any]]) -> list[Attachment]:
    out = [Attachment("image", str(ref.get("path", "")), str(ref.get("name") or "image"),
                      int(ref.get("size") or 0), str(ref.get("media_type") or ""),
                      int(ref.get("width") or 0), int(ref.get("height") or 0)) for ref in images]
    out += [Attachment("file", "", name, 0) for name in attached_file_names(content)]
    return out


def wrap_notes(notes: list[str]) -> str:
    return "".join(f"{NOTE_OPEN}\n{n}\n{NOTE_CLOSE}\n" for n in notes) + "\n"


def strip_notes(content: str) -> str:
    return _TAGGED_NOTES.sub("", content, count=1)


def has_note(messages: list, note: str) -> bool:
    return any(m.role == "user" and note in m.content for m in messages)


def visible_prompt(content: str) -> str:
    from rbhcode.skills import invocation_label

    content = strip_notes(content)
    label = invocation_label(content)
    if label is not None:
        return label
    cut = len(content)
    for header in (FILES_HEADER, MENTIONS_HEADER):
        idx = content.find(f"\n\n{header}\n\n<file ")
        if idx != -1:
            cut = min(cut, idx)
    if content.startswith(f"{FILES_HEADER}\n\n<file "):
        return ""
    return content[:cut]


def attached_file_names(content: str) -> list[str]:
    names: list[str] = []
    for header in (FILES_HEADER, MENTIONS_HEADER):
        idx = content.find(f"{header}\n\n<file ")
        if idx != -1:
            names += re.findall(r'^<file path="([^"]+)">$', content[idx:], flags=re.M)
    return names


def uploads_dir() -> Path:
    return attachments_dir(create=False) / "uploads"


def _upload_folder(path: str) -> Path | None:
    root = uploads_dir()
    try:
        rel = Path(path).resolve().relative_to(root.resolve())
    except (ValueError, OSError, RuntimeError):
        return None
    return root / rel.parts[0] if len(rel.parts) >= 2 else None


def _remove_upload_folder(folder: Path) -> bool:
    if folder.is_symlink() or not folder.is_dir():
        return False
    shutil.rmtree(folder, ignore_errors=True)
    return not folder.exists()


def release_attachments(refs: tuple[set[str], set[str]] | None) -> int:
    if not refs:
        return 0
    # Local import to avoid a circular import.
    from rbhcode.chatdb import attachment_refs

    keep = attachment_refs()
    if keep is None:
        return 0
    images, paths = refs
    keep_images, keep_paths = keep
    removed = 0
    root = attachments_dir(create=False)
    for name in images - keep_images:
        if not name or name != Path(name).name or name.startswith("."):
            continue
        try:
            (root / name).unlink()
            removed += 1
        except OSError:
            continue
    keep_folders = {f for f in map(_upload_folder, keep_paths) if f}
    done: set[Path] = set()
    for path in paths:
        folder = _upload_folder(path)
        if folder and folder not in keep_folders and folder not in done:
            done.add(folder)
            removed += _remove_upload_folder(folder)
    return removed


def prune_unreferenced(min_age: float = 86400.0) -> int:
    root = attachments_dir(create=False)
    if not root.is_dir():
        return 0
    # Local import to avoid a circular import.
    from rbhcode.chatdb import attachment_refs

    refs = attachment_refs()
    if refs is None:
        return 0
    keep, keep_paths = refs
    keep_folders = {f.name for f in map(_upload_folder, keep_paths) if f}
    removed, now = 0, time.time()
    uploads = uploads_dir()
    for f in root.iterdir():
        try:
            if f.is_dir():
                continue
            if f.name not in keep and now - f.stat().st_mtime > min_age:
                f.unlink()
                removed += 1
        except OSError:
            continue
    if uploads.is_dir():
        for folder in uploads.iterdir():
            try:
                if folder.name not in keep_folders and now - folder.stat().st_mtime > min_age:
                    removed += _remove_upload_folder(folder)
            except OSError:
                continue
    return removed
