"""Announcements: speak typed text with piper, play saved sound files.

Speech is rendered as the service user into a temp folder Asterisk can read,
then played with ``rpt localplay`` (this node only) or ``rpt playback``
(this node and every connected link). Saving an announcement goes through the
root helper because the sounds folder belongs to root and asterisk.

Uploaded MP3 and WAV files are converted to 8 kHz mu-law by sox, still as the
service user and under resource limits, so the root helper only ever receives
raw mu-law audio.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import stat
import tempfile
import unicodedata
from pathlib import Path
from typing import Awaitable, Callable

SOUND_EXTS = {".ulaw": 8000, ".ul": 8000, ".alaw": 8000, ".gsm": 1650, ".sln": 16000, ".wav": None, ".g722": 8000}
SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,120}")
ANNOUNCE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
ANNOUNCE_DIR = "announcements"
SCOPES = {"local": "localplay", "links": "playback"}
# Prefer systemd RuntimeDirectory (/run/smelite/tts); /tmp only when not under systemd.
TEMP_DIR = Path(tempfile.gettempdir()) / "smelite-tts"
UPLOAD_TYPES = {".mp3": "mp3", ".wav": "wav"}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_SECONDS = 600
POLITE_WAIT = 300
# sox decodes files from the browser, so it gets a CPU, memory, and output cap.
SOX_LIMITS = ("--cpu=60", f"--as={512 * 1024 * 1024}", f"--fsize={8000 * (MAX_SECONDS + 2)}")

log = logging.getLogger("smelite")


class SoundError(ValueError):
    """A sound request was refused."""


def clean_text(text: str, limit: int) -> str:
    text = "".join(ch if unicodedata.category(ch)[0] != "C" else " " for ch in text)
    text = " ".join(text.split())
    if not text:
        raise SoundError("type something to say")
    if len(text) > limit:
        raise SoundError(f"keep it under {limit} characters")
    return text


def tts_dir() -> Path:
    """Folder Asterisk can read for rendered speech.

    Under the packaged unit, systemd sets RUNTIME_DIRECTORY (mode 0755) to a
    service-owned path outside world-writable /tmp. Use that directory itself so
    UMask=0077 never leaves a 0700 child Asterisk cannot traverse. Fall back to
    TEMP_DIR for demo and tests (ensure_tts_dir still chmod's it to 0755).

    Systemd may put several colon-separated paths in RUNTIME_DIRECTORY when the
    unit lists multiple RuntimeDirectory= entries; use the first real path.
    """
    runtime = os.environ.get("RUNTIME_DIRECTORY", "").strip()
    if runtime:
        first = next((part for part in runtime.split(":") if part), "")
        if first:
            return Path(first)
    return TEMP_DIR


def _reject_symlink_components(path: Path) -> None:
    """Refuse any symlink in the path so chmod cannot follow a planted redirect."""
    parts = path.parts
    if not parts:
        raise SoundError(f"TTS folder {path} is not a usable directory")
    current = Path(parts[0])
    if current.is_symlink():
        raise SoundError(f"TTS folder {path} is a symlink; remove it and try again")
    for part in parts[1:]:
        current = current / part
        if current.is_symlink():
            raise SoundError(f"TTS folder {path} is a symlink; remove it and try again")


def ensure_tts_dir(path: Path) -> Path:
    """Create or reuse a real directory we own; never chmod through a symlink.

    A planted symlink at a predictable /tmp name used to make ``os.chmod``
    widen ``/var/lib/sm-elite`` to 0755. Refuse links and foreign owners.
    Open with ``O_NOFOLLOW`` and ``fchmod`` so a replace between check and chmod
    cannot retarget the mode change (relevant for the non-systemd /tmp fallback).
    """
    path = Path(path)
    if not path.exists():
        parent = path.parent
        _reject_symlink_components(parent)
        try:
            os.mkdir(path, 0o755)
        except FileExistsError:
            pass
        except OSError as exc:
            raise SoundError(f"TTS folder {path} could not be created: {exc.strerror}") from exc
    _reject_symlink_components(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise SoundError(f"TTS folder {path} is not a usable directory") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode):
            raise SoundError(f"TTS folder {path} is not a usable directory")
        if info.st_uid != os.geteuid():
            raise SoundError(f"TTS folder {path} is not owned by SM-Elite")
        # Always chmod: with UMask=0077 a fresh mkdir(0o755) is actually 0700.
        # Asterisk plays extensionless paths under this 0755 directory (0644 audio).
        os.fchmod(fd, 0o755)
    finally:
        os.close(fd)
    return path


class Sounds:
    def __init__(
        self,
        settings,
        helper: Callable[[list[str], bytes | None], Awaitable[str]],
        demo: bool = False,
        check_folder: Callable[[], Awaitable[None]] | None = None,
    ):
        self.dir = settings.sounds_dir
        self.check_folder = check_folder
        self.voices_dir = settings.voices_dir
        self.piper = settings.piper
        self.sox = settings.sox
        self.max_chars = settings.tts_max_chars
        self.helper = helper
        self.demo = demo
        self._lock = asyncio.Lock()
        self._demo_saved: dict[str, float] = {"announcements/net-tonight": 6.2}

    def tts_ready(self) -> bool:
        if self.demo:
            return True
        return os.access(self.piper, os.X_OK) and os.access(self.sox, os.X_OK) and bool(self.voices())

    def voices(self) -> list[str]:
        if self.demo:
            return ["en_US-amy-low", "en_US-ryan-low"]
        try:
            models = sorted(self.voices_dir.glob("*.onnx"))
        except OSError:
            return []
        return [model.stem for model in models if model.with_name(model.name + ".json").exists()]

    def library(self) -> list[dict]:
        if self.demo:
            found = {"reboot": 2.3, "ip-address": 2.1, **self._demo_saved}
            return [self._entry(name, seconds) for name, seconds in sorted(found.items())]
        entries: dict[str, dict] = {}
        for folder in (self.dir, self.dir / ANNOUNCE_DIR):
            try:
                files = sorted(path for path in folder.iterdir() if path.is_file())
            except OSError:
                continue
            for path in files:
                rate = SOUND_EXTS.get(path.suffix.lower(), 0)
                if rate == 0:
                    continue
                name = path.relative_to(self.dir).with_suffix("").as_posix()
                if not SAFE_NAME.fullmatch(name) or ".." in name or name in entries:
                    continue
                seconds = round(path.stat().st_size / rate, 1) if rate else None
                entries[name] = self._entry(name, seconds)
        return list(entries.values())

    @staticmethod
    def _entry(name: str, seconds: float | None) -> dict:
        return {"name": name, "seconds": seconds, "saved": name.startswith(ANNOUNCE_DIR + "/")}

    def resolve(self, name: str) -> str:
        if not any(entry["name"] == name for entry in self.library()):
            raise SoundError("that sound is not in the library")
        return str(self.dir / name)

    async def speak(self, text: str, voice: str) -> tuple[str, float]:
        """Render ``text`` and return (path without extension, seconds)."""
        text = clean_text(text, self.max_chars)
        if voice not in self.voices():
            raise SoundError("pick one of the installed voices")
        if self.demo:
            return str(tts_dir() / "demo"), round(len(text) / 14, 1)
        if self._lock.locked():
            raise SoundError("another announcement is being prepared; try again in a moment")
        async with self._lock:
            folder = ensure_tts_dir(tts_dir())
            fd, base = tempfile.mkstemp(prefix="tts-", dir=folder)
            os.close(fd)
            os.unlink(base)
            wav, ulaw = base + ".wav", base + ".ul"
            try:
                model = self.voices_dir / f"{voice}.onnx"
                await self._run([self.piper, "--model", str(model), "--output_file", wav], text.encode())
                await self._run([self.sox, wav, "-r", "8000", "-c", "1", "-t", "ul", ulaw])
                # Asterisk must read this; fchmod the real file (UMask would leave 0600).
                try:
                    ul_fd = os.open(ulaw, os.O_RDONLY | os.O_NOFOLLOW)
                except OSError as exc:
                    raise SoundError("TTS output is not a usable audio file") from exc
                try:
                    os.fchmod(ul_fd, 0o644)
                finally:
                    os.close(ul_fd)
            except BaseException:
                if os.path.exists(ulaw):
                    os.unlink(ulaw)
                raise
            finally:
                if os.path.exists(wav):
                    os.unlink(wav)
        seconds = round(os.path.getsize(ulaw) / 8000, 1)
        asyncio.get_running_loop().call_later(seconds + 120 + POLITE_WAIT, _remove, ulaw)
        return base, seconds

    async def save(self, name: str, text: str, voice: str) -> dict:
        if not ANNOUNCE_NAME.fullmatch(name):
            raise SoundError("use lowercase letters, numbers, - and _ for the name (up to 40)")
        await self._check_folder()
        base, seconds = await self.speak(text, voice)
        if self.demo:
            self._demo_saved[f"{ANNOUNCE_DIR}/{name}"] = seconds
        else:
            try:
                data = Path(base + ".ul").read_bytes()
            finally:
                _remove(base + ".ul")
            await self.helper(["sound-save", name], data)
        return self._entry(f"{ANNOUNCE_DIR}/{name}", seconds)

    def upload_ready(self) -> bool:
        return self.demo or os.access(self.sox, os.X_OK)

    async def upload(self, name: str, filename: str, data: bytes) -> dict:
        """Convert an uploaded MP3 or WAV file and save it as an announcement."""
        if not ANNOUNCE_NAME.fullmatch(name):
            raise SoundError("use lowercase letters, numbers, - and _ for the name (up to 40)")
        kind = UPLOAD_TYPES.get(Path(filename).suffix.lower())
        if kind is None:
            raise SoundError("upload an MP3 or WAV file")
        if not data:
            raise SoundError("that file is empty")
        if len(data) > MAX_UPLOAD_BYTES:
            raise SoundError(f"keep uploads under {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
        if self.demo:
            seconds = round(min(len(data) / 16000, MAX_SECONDS), 1)
            self._demo_saved[f"{ANNOUNCE_DIR}/{name}"] = seconds
            return self._entry(f"{ANNOUNCE_DIR}/{name}", seconds)
        if not self.upload_ready():
            raise SoundError("uploads need sox on the node")
        await self._check_folder()
        if self._lock.locked():
            raise SoundError("another sound is being prepared; try again in a moment")
        async with self._lock:
            with tempfile.TemporaryDirectory(prefix="smelite-upload-") as work:
                source = Path(work) / f"upload.{kind}"
                target = Path(work) / "upload.ul"
                source.write_bytes(data)
                limits = [prlimit, *SOX_LIMITS, "--"] if (prlimit := shutil.which("prlimit")) else []
                try:
                    await self._run([
                        *limits, self.sox, "-t", kind, str(source),
                        "-r", "8000", "-c", "1", "-t", "ul", str(target), "trim", "0", str(MAX_SECONDS + 1),
                    ], label="sox")
                except SoundError as exc:
                    log.warning("sound: could not convert upload %s: %s", name, exc)
                    raise SoundError(f"that file could not be read as {kind.upper()} audio") from exc
                audio = target.read_bytes() if target.exists() else b""
        if not audio:
            raise SoundError("sox could not read any audio from that file")
        if len(audio) > MAX_SECONDS * 8000:
            raise SoundError(f"keep uploads under {MAX_SECONDS // 60} minutes")
        await self.helper(["sound-save", name], audio)
        return self._entry(f"{ANNOUNCE_DIR}/{name}", round(len(audio) / 8000, 1))

    async def delete(self, name: str) -> None:
        short = name.removeprefix(ANNOUNCE_DIR + "/")
        if not ANNOUNCE_NAME.fullmatch(short):
            raise SoundError("only saved announcements can be deleted")
        if self.demo:
            self._demo_saved.pop(f"{ANNOUNCE_DIR}/{short}", None)
            return
        await self._check_folder()
        await self.helper(["sound-delete", short], None)

    async def _check_folder(self) -> None:
        if self.check_folder is not None and not self.demo:
            await self.check_folder()

    async def _run(self, argv: list[str], stdin: bytes | None = None, label: str = "") -> None:
        label = label or Path(argv[0]).name
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise SoundError(f"{label} could not start: {exc.strerror}") from exc
        try:
            _, err = await asyncio.wait_for(proc.communicate(stdin or b""), timeout=90)
        except asyncio.TimeoutError as exc:
            proc.kill()
            await proc.wait()
            raise SoundError(f"{label} took too long") from exc
        if proc.returncode != 0:
            tail = err.decode(errors="replace").strip().splitlines()[-1:] or ["failed"]
            raise SoundError(f"{label}: {tail[0][:200]}")


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass
