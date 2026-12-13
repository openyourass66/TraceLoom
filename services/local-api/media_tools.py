"""Extract text from local media with trustworthy command-line tools.

Only executables resolved from absolute ``PATH`` entries are used. The current
working directory is never searched, child processes run without a shell or a
console window, and every temporary artifact is removed after use.

``ZHIJI_OCR_LANG`` overrides the Tesseract language list (default
``chi_sim+eng``) and ``ZHIJI_WHISPER_MODEL`` must point at an absolute
whisper.cpp model file when transcription is requested.
"""

from __future__ import annotations

import os
import windows_ocr
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Sequence

MAX_PDF_PAGES = 50
MAX_MEDIA_SECONDS = 2 * 60 * 60
MAX_TEXT_CHARS = 1_000_000
MAX_TEXT_BYTES = MAX_TEXT_CHARS * 4
MAX_PROCESS_OUTPUT_BYTES = 4_000_000
MAX_PDF_IMAGE_BYTES = 64 * 1024 * 1024
MAX_AUDIO_BYTES = 16000 * 2 * MAX_MEDIA_SECONDS + 1024 * 1024

OCR_TIMEOUT_SECONDS = 60.0
FFMPEG_TIMEOUT_SECONDS = 300.0
TRANSCRIBE_TIMEOUT_SECONDS = 1800.0
_POLL_SECONDS = 0.05
_LANGUAGE_PATTERN = re.compile(r"[A-Za-z0-9_+.\-]+")


class MediaError(Exception):
    """A media extraction failure whose string value is its machine code."""

    CODES = frozenset({"missing_tool", "missing_model", "no_text", "limit", "failed"})

    def __init__(self, code: str) -> None:
        if code not in self.CODES:
            raise ValueError(f"unknown media error code: {code}")
        self.code = code
        super().__init__(code)

    def __str__(self) -> str:
        return self.code


def _executable_extensions() -> tuple[str, ...]:
    if os.name != "nt":
        return ("",)
    # Do not execute batch files: Popen would delegate them to cmd.exe.
    return (".exe", ".com")


def _which_tool(name: str) -> str | None:
    if not name or (os.altsep and os.altsep in name) or os.sep in name:
        return None
    try:
        cwd = Path.cwd().resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        cwd = None

    for raw_directory in os.environ.get("PATH", "").split(os.pathsep):
        if not raw_directory:
            continue
        directory = Path(raw_directory)
        if not directory.is_absolute():
            continue
        try:
            directory = directory.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            continue
        if not directory.is_dir() or (cwd is not None and directory == cwd):
            continue
        for extension in _executable_extensions():
            candidate = directory / f"{name}{extension}"
            try:
                if not candidate.is_file() or not os.access(candidate, os.X_OK):
                    continue
                resolved = candidate.resolve(strict=True)
            except (OSError, RuntimeError, ValueError):
                continue
            if cwd is not None and resolved.is_relative_to(cwd):
                continue
            return str(resolved)
    return None


def _tool(name: str) -> str:
    path = _which_tool(name)
    if path is None:
        raise MediaError("missing_tool")
    return path


def _child_environment() -> dict[str, str]:
    environment = dict(os.environ)
    for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "FFREPORT"):
        environment.pop(name, None)
    return environment


def _stop(process: subprocess.Popen[bytes]) -> None:
    try:
        process.kill()
    except OSError:
        pass
    try:
        process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _wait_for(
    process: subprocess.Popen[bytes],
    stdout_path: Path,
    stderr_path: Path,
    timeout: float,
    output_limit: int,
) -> None:
    deadline = time.monotonic() + timeout
    try:
        while process.poll() is None:
            if time.monotonic() >= deadline:
                raise MediaError("limit")
            try:
                if (
                    stdout_path.stat().st_size > output_limit
                    or stderr_path.stat().st_size > output_limit
                ):
                    raise MediaError("limit")
            except OSError:
                pass
            time.sleep(_POLL_SECONDS)
    finally:
        if process.poll() is None:
            _stop(process)


def _read_limited(path: Path, limit: int) -> bytes:
    try:
        if path.stat().st_size > limit:
            raise MediaError("limit")
        return path.read_bytes()
    except OSError:
        raise MediaError("failed") from None


def _run(
    command: Sequence[str],
    *,
    timeout: float,
    workdir: Path | None = None,
    output_limit: int = MAX_PROCESS_OUTPUT_BYTES,
) -> tuple[int, str, str]:
    with tempfile.TemporaryDirectory(prefix="zhiji-media-process-") as directory:
        stdout_path = Path(directory) / "stdout"
        stderr_path = Path(directory) / "stderr"
        work_directory = Path(directory) / "work"
        work_directory.mkdir()
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with stdout_path.open("wb") as stdout_file, stderr_path.open("wb") as stderr_file:
            try:
                process = subprocess.Popen(
                    list(command),
                    cwd=str(workdir if workdir is not None else work_directory),
                    env=_child_environment(),
                    stdin=subprocess.DEVNULL,
                    stdout=stdout_file,
                    stderr=stderr_file,
                    shell=False,
                    creationflags=creationflags,
                    close_fds=True,
                )
            except FileNotFoundError:
                raise MediaError("missing_tool") from None
            except (OSError, ValueError):
                raise MediaError("failed") from None
            _wait_for(process, stdout_path, stderr_path, timeout, output_limit)

        stdout = _read_limited(stdout_path, output_limit).decode("utf-8", "replace")
        stderr = _read_limited(stderr_path, output_limit).decode("utf-8", "replace")
        return int(process.returncode), stdout, stderr


def _run_checked(
    command: Sequence[str],
    *,
    timeout: float,
    workdir: Path | None = None,
    output_limit: int = MAX_PROCESS_OUTPUT_BYTES,
) -> str:
    returncode, stdout, _ = _run(
        command, timeout=timeout, workdir=workdir, output_limit=output_limit
    )
    if returncode != 0:
        raise MediaError("failed")
    return stdout


def _require_file(path: Path) -> Path:
    try:
        resolved = Path(path).resolve(strict=True)
    except (OSError, RuntimeError):
        raise MediaError("failed") from None
    if not resolved.is_file():
        raise MediaError("failed")
    return resolved


def _normalise_text(text: str) -> str:
    value = text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(value) > MAX_TEXT_CHARS:
        raise MediaError("limit")
    return value


def _require_text(text: str) -> str:
    value = _normalise_text(text)
    if not value:
        raise MediaError("no_text")
    return value


def _check_size(path: Path, limit: int) -> int:
    try:
        size = path.stat().st_size
    except OSError:
        raise MediaError("failed") from None
    if size > limit:
        raise MediaError("limit")
    return size


def _read_text_file(path: Path) -> str:
    _check_size(path, MAX_TEXT_BYTES)
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        raise MediaError("failed") from None


def _ocr_language() -> str:
    language = os.environ.get("ZHIJI_OCR_LANG", "chi_sim+eng").strip()
    if not language or _LANGUAGE_PATTERN.fullmatch(language) is None:
        raise MediaError("failed")
    return language


def _whisper_model() -> Path:
    raw_model = os.environ.get("ZHIJI_WHISPER_MODEL", "").strip()
    if not raw_model:
        raise MediaError("missing_model")
    model = Path(raw_model)
    if not model.is_absolute():
        raise MediaError("missing_model")
    try:
        resolved = model.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise MediaError("missing_model") from None
    if not resolved.is_file():
        raise MediaError("missing_model")
    return resolved


def _ocr_engine() -> str | None:
    executable = _which_tool("tesseract")
    if executable is None and not windows_ocr.available():
        raise MediaError("missing_tool")
    return executable


def _ocr_image(tesseract: str | None, image: Path, language: str) -> str:
    if tesseract is None:
        return _normalise_text(windows_ocr.recognize(image))
    output = _run_checked(
        [tesseract, str(image), "stdout", "-l", language],
        timeout=OCR_TIMEOUT_SECONDS,
    )
    return _normalise_text(output)


def _page_order(path: Path) -> tuple[int, str]:
    match = re.search(r"(\d+)$", path.stem)
    return (int(match.group(1)) if match else 0, path.name)


def _ocr_pdf(pdf: Path) -> str:
    tesseract = _ocr_engine()
    pdftoppm = _tool("pdftoppm")
    language = _ocr_language()
    with tempfile.TemporaryDirectory(prefix="zhiji-media-pdf-") as directory:
        prefix = Path(directory) / "page"
        _run_checked(
            [
                pdftoppm,
                "-png",
                "-scale-to",
                "2800",
                "-f",
                "1",
                "-l",
                str(MAX_PDF_PAGES),
                str(pdf),
                str(prefix),
            ],
            timeout=OCR_TIMEOUT_SECONDS,
        )
        pages = sorted(
            (path for path in Path(directory).glob("page*.png") if path.is_file()),
            key=_page_order,
        )
        if not pages:
            raise MediaError("no_text")
        if len(pages) > MAX_PDF_PAGES:
            raise MediaError("limit")
        texts = []
        for page in pages:
            _check_size(page, MAX_PDF_IMAGE_BYTES)
            text = _ocr_image(tesseract, page, language)
            if text:
                texts.append(text)
        return _require_text("\n\n".join(texts))


def _ffmpeg_input(ffmpeg: str, source: Path) -> list[str]:
    return [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-format_whitelist",
        "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,wav,mp3,flac,ogg,aac",
        "-protocol_whitelist",
        "file",
        "-i",
        str(source),
    ]


def _extract_subtitles(source: Path) -> str:
    ffmpeg = _tool("ffmpeg")
    with tempfile.TemporaryDirectory(prefix="zhiji-media-subtitle-") as directory:
        output = Path(directory) / "subtitle.srt"
        _run_checked(
            [
                *_ffmpeg_input(ffmpeg, source),
                "-t",
                str(MAX_MEDIA_SECONDS),
                "-map",
                "0:s:0",
                "-c:s",
                "srt",
                "-f",
                "srt",
                str(output),
            ],
            timeout=FFMPEG_TIMEOUT_SECONDS,
        )
        if not output.is_file():
            raise MediaError("no_text")
        return _require_text(_read_text_file(output))


def _transcribe(source: Path) -> str:
    ffmpeg = _tool("ffmpeg")
    whisper = _tool("whisper-cli")
    model = _whisper_model()
    with tempfile.TemporaryDirectory(prefix="zhiji-media-audio-") as directory:
        wav = Path(directory) / "audio.wav"
        _run_checked(
            [
                *_ffmpeg_input(ffmpeg, source),
                "-t",
                str(MAX_MEDIA_SECONDS),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                "-f",
                "wav",
                str(wav),
            ],
            timeout=FFMPEG_TIMEOUT_SECONDS,
        )
        if not wav.is_file():
            raise MediaError("failed")
        if _check_size(wav, MAX_AUDIO_BYTES) == 0:
            raise MediaError("no_text")
        output = _run_checked(
            [whisper, "-m", str(model), "-f", str(wav), "-l", "auto", "-nt"],
            timeout=TRANSCRIBE_TIMEOUT_SECONDS,
        )
        return _require_text(output)


def extract_media(path: Path, mode: str) -> str:
    """Return text extracted from ``path`` with the requested media mode."""

    try:
        source = _require_file(path)
        selected = str(mode).strip().lower()
        if selected == "ocr":
            if source.suffix.lower() == ".pdf":
                return _ocr_pdf(source)
            return _require_text(_ocr_image(_ocr_engine(), source, _ocr_language()))
        if selected == "subtitles":
            return _extract_subtitles(source)
        if selected == "transcribe":
            return _transcribe(source)
        raise MediaError("failed")
    except MediaError:
        raise
    except (OSError, ValueError, UnicodeError):
        raise MediaError("failed") from None


def tools_status() -> dict[str, bool]:
    raw_model = os.environ.get("ZHIJI_WHISPER_MODEL", "").strip()
    model_ready = False
    if raw_model:
        model = Path(raw_model)
        try:
            model_ready = model.is_absolute() and model.is_file()
        except (OSError, RuntimeError, ValueError):
            model_ready = False
    return {
        "tesseract": _which_tool("tesseract") is not None,
        "windows_ocr": windows_ocr.available(),
        "pdftoppm": _which_tool("pdftoppm") is not None,
        "ffmpeg": _which_tool("ffmpeg") is not None,
        "whisper": _which_tool("whisper-cli") is not None,
        "model": model_ready,
    }


__all__ = ["MediaError", "extract_media", "tools_status"]
