"""Verify media extraction commands, limits and error codes without real tools."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
import tempfile
from unittest.mock import patch

import media_tools
from media_tools import (
    MAX_MEDIA_SECONDS,
    MAX_PDF_PAGES,
    MAX_TEXT_CHARS,
    MediaError,
    extract_media,
    tools_status,
)


def expect_error(code: str, action) -> None:
    try:
        action()
    except MediaError as error:
        assert str(error) == code, (str(error), code)
        assert error.code == code
    else:
        raise AssertionError(f"expected MediaError({code!r})")


def fake_tools(mapping: dict[str, str | None]):
    return lambda name: mapping.get(name)


@patch.object(media_tools.windows_ocr, "available", new=lambda: False)
@patch.dict(os.environ, {"ZHIJI_WHISPER_MODEL": ""})
def test_tools_status() -> None:
    with tempfile.TemporaryDirectory(prefix="zhiji-media-test-") as directory:
        model = Path(directory) / "ggml-model.bin"
        model.write_bytes(b"model")
        installed = fake_tools({
            "tesseract": "C:/tools/tesseract.exe",
            "pdftoppm": "C:/tools/pdftoppm.exe",
            "ffmpeg": "C:/tools/ffmpeg.exe",
            "whisper-cli": "C:/tools/whisper-cli.exe",
        })
        with patch.object(media_tools, "_which_tool", new=installed):
            with patch.dict(os.environ, {"ZHIJI_WHISPER_MODEL": str(model)}):
                status = tools_status()
            assert status == {
                "tesseract": True,
                "windows_ocr": False,
                "pdftoppm": True,
                "ffmpeg": True,
                "whisper": True,
                "model": True,
            }
            assert list(status) == ["tesseract", "windows_ocr", "pdftoppm", "ffmpeg", "whisper", "model"]
            with patch.dict(os.environ, {"ZHIJI_WHISPER_MODEL": "relative-model.bin"}):
                assert tools_status()["model"] is False
            with patch.dict(os.environ, {"ZHIJI_WHISPER_MODEL": ""}):
                assert tools_status()["model"] is False
        with patch.object(media_tools, "_which_tool", new=lambda name: None):
            assert tools_status() == {
                "tesseract": False,
                "windows_ocr": False,
                "pdftoppm": False,
                "ffmpeg": False,
                "whisper": False,
                "model": False,
            }


def test_tool_resolution_ignores_cwd() -> None:
    with tempfile.TemporaryDirectory(prefix="zhiji-media-test-") as directory:
        root = Path(directory)
        untrusted = root / "cwd"
        trusted = root / "bin"
        untrusted.mkdir()
        trusted.mkdir()
        executable = "tesseract.exe" if os.name == "nt" else "tesseract"
        for folder in (untrusted, trusted):
            candidate = folder / executable
            candidate.write_bytes(b"fake")
            if os.name != "nt":
                candidate.chmod(0o755)

        previous = Path.cwd()
        os.chdir(untrusted)
        try:
            path = f"{untrusted}{os.pathsep}{trusted}"
            with patch.dict(os.environ, {"PATH": path}):
                found = media_tools._which_tool("tesseract")
                assert found is not None
                assert Path(found) == (trusted / executable).resolve()
            with patch.dict(os.environ, {"PATH": str(untrusted)}):
                assert media_tools._which_tool("tesseract") is None
        finally:
            os.chdir(previous)


class FinishedProcess:
    returncode = 0

    def poll(self) -> int:
        return 0

    def kill(self) -> None:
        pass

    def wait(self, timeout: float | None = None) -> int:
        return 0


def test_process_flags() -> None:
    with tempfile.TemporaryDirectory(prefix="zhiji-media-test-") as directory:
        executable = Path(directory) / "tool.exe"
        executable.write_bytes(b"")
        with patch.object(
            media_tools.subprocess, "Popen", return_value=FinishedProcess()
        ) as popen:
            code, stdout, stderr = media_tools._run([str(executable)], timeout=1)
        kwargs = popen.call_args.kwargs
        assert code == 0 and stdout == "" and stderr == ""
        assert kwargs["shell"] is False
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["cwd"] is not None
        assert Path(kwargs["cwd"]).name == "work"
        if os.name == "nt":
            assert kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW


def test_process_limits() -> None:
    with tempfile.TemporaryDirectory(prefix="zhiji-media-test-") as directory:
        missing = Path(directory) / "missing-tool"
        expect_error(
            "missing_tool",
            lambda: media_tools._run([str(missing)], timeout=5),
        )

    code, stdout, _ = media_tools._run(
        [sys.executable, "-c", "print('ok')"], timeout=15
    )
    assert code == 0 and stdout.strip() == "ok"
    expect_error(
        "limit",
        lambda: media_tools._run(
            [sys.executable, "-c", "print('x' * 10000)"],
            timeout=15,
            output_limit=100,
        ),
    )
    expect_error(
        "limit",
        lambda: media_tools._run(
            [getattr(sys, "_base_executable", sys.executable), "-c", "import time; time.sleep(5)"],
            timeout=0.4,
        ),
    )


def test_image_ocr_command_and_limits() -> None:
    with tempfile.TemporaryDirectory(prefix="zhiji-media-test-") as directory:
        root = Path(directory)
        image = root / "scan.png"
        image.write_bytes(b"png")
        tesseract = "C:/trusted/tesseract.exe"
        calls: list[list[str]] = []

        def fake_run(command, *, timeout, workdir=None, output_limit=4_000_000):
            calls.append(list(command))
            return 0, " 识别文本\r\n", ""

        with patch.object(
            media_tools, "_which_tool", new=fake_tools({"tesseract": tesseract})
        ), patch.object(media_tools, "_run", new=fake_run):
            assert extract_media(image, "OCR") == "识别文本"

        assert calls[0] == [tesseract, str(image.resolve()), "stdout", "-l", "chi_sim+eng"]

        calls.clear()
        with patch.dict(os.environ, {"ZHIJI_OCR_LANG": "eng"}):
            with patch.object(
                media_tools, "_which_tool", new=fake_tools({"tesseract": tesseract})
            ), patch.object(media_tools, "_run", new=fake_run):
                assert extract_media(image, "ocr") == "识别文本"
        assert calls[0][-1] == "eng"

        def empty_run(command, *, timeout, workdir=None, output_limit=4_000_000):
            return 0, " \r\n", ""

        with patch.object(
            media_tools, "_which_tool", new=fake_tools({"tesseract": tesseract})
        ), patch.object(media_tools, "_run", new=empty_run):
            expect_error("no_text", lambda: extract_media(image, "ocr"))

        def oversized_run(command, *, timeout, workdir=None, output_limit=4_000_000):
            return 0, "x" * (MAX_TEXT_CHARS + 1), ""

        with patch.object(
            media_tools, "_which_tool", new=fake_tools({"tesseract": tesseract})
        ), patch.object(media_tools, "_run", new=oversized_run):
            expect_error("limit", lambda: extract_media(image, "ocr"))

        with patch.object(media_tools, "_which_tool", new=lambda name: None):
            with patch.object(media_tools.windows_ocr, "available", return_value=False):
                expect_error("missing_tool", lambda: extract_media(image, "ocr"))
            with patch.object(media_tools.windows_ocr, "available", return_value=True), patch.object(
                media_tools.windows_ocr, "recognize", return_value="系统识别"
            ):
                assert extract_media(image, "ocr") == "系统识别"

        expect_error("failed", lambda: extract_media(root / "missing.png", "ocr"))
        expect_error("failed", lambda: extract_media(image, "unknown"))


def test_pdf_ocr_pages() -> None:
    with tempfile.TemporaryDirectory(prefix="zhiji-media-test-") as directory:
        root = Path(directory)
        pdf = root / "document.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        tesseract = "C:/trusted/tesseract.exe"
        pdftoppm = "C:/trusted/pdftoppm.exe"
        calls: list[list[str]] = []

        def fake_run(command, *, timeout, workdir=None, output_limit=4_000_000):
            calls.append(list(command))
            if command[0] == pdftoppm:
                prefix = Path(command[-1])
                for index in (1, 2, 10):
                    (prefix.parent / f"page-{index}.png").write_bytes(b"page")
                return 0, "", ""
            return 0, f"text {Path(command[1]).stem}", ""

        tools = fake_tools({"tesseract": tesseract, "pdftoppm": pdftoppm})
        with patch.object(media_tools, "_which_tool", new=tools), patch.object(
            media_tools, "_run", new=fake_run
        ):
            assert extract_media(pdf, "ocr") == (
                "text page-1\n\ntext page-2\n\ntext page-10"
            )

        render = calls[0]
        assert render[0] == pdftoppm
        assert render[render.index("-f") + 1] == "1"
        assert render[render.index("-l") + 1] == str(MAX_PDF_PAGES)
        assert render[-2] == str(pdf.resolve())
        assert len([call for call in calls if call[0] == tesseract]) == 3

        def too_many_run(command, *, timeout, workdir=None, output_limit=4_000_000):
            if command[0] == pdftoppm:
                prefix = Path(command[-1])
                for index in range(1, MAX_PDF_PAGES + 2):
                    (prefix.parent / f"page-{index}.png").write_bytes(b"page")
                return 0, "", ""
            return 0, "text", ""

        with patch.object(media_tools, "_which_tool", new=tools), patch.object(
            media_tools, "_run", new=too_many_run
        ):
            expect_error("limit", lambda: extract_media(pdf, "ocr"))

        def no_pages_run(command, *, timeout, workdir=None, output_limit=4_000_000):
            return 0, "", ""

        with patch.object(media_tools, "_which_tool", new=tools), patch.object(
            media_tools, "_run", new=no_pages_run
        ):
            expect_error("no_text", lambda: extract_media(pdf, "ocr"))


def test_subtitle_extraction() -> None:
    with tempfile.TemporaryDirectory(prefix="zhiji-media-test-") as directory:
        root = Path(directory)
        video = root / "clip.mp4"
        video.write_bytes(b"video")
        ffmpeg = "C:/trusted/ffmpeg.exe"
        calls: list[list[str]] = []

        def fake_run(command, *, timeout, workdir=None, output_limit=4_000_000):
            calls.append(list(command))
            Path(command[-1]).write_text(
                "1\n00:00:01,000 --> 00:00:02,000\n你好\n", encoding="utf-8"
            )
            return 0, "", ""

        with patch.object(
            media_tools, "_which_tool", new=fake_tools({"ffmpeg": ffmpeg})
        ), patch.object(media_tools, "_run", new=fake_run):
            assert "你好" in extract_media(video, "subtitles")

        command = calls[0]
        assert command[0] == ffmpeg
        assert "-nostdin" in command
        assert command[command.index("-protocol_whitelist") + 1] == "file"
        assert command[command.index("-i") + 1] == str(video.resolve())
        assert command[command.index("-t") + 1] == str(MAX_MEDIA_SECONDS)
        assert command[command.index("-map") + 1] == "0:s:0"
        assert command[command.index("-c:s") + 1] == "srt"
        assert command[command.index("-f") + 1] == "srt"

        def failed_run(command, *, timeout, workdir=None, output_limit=4_000_000):
            return 1, "", ""

        with patch.object(
            media_tools, "_which_tool", new=fake_tools({"ffmpeg": ffmpeg})
        ), patch.object(media_tools, "_run", new=failed_run):
            expect_error("failed", lambda: extract_media(video, "subtitles"))

        def no_output_run(command, *, timeout, workdir=None, output_limit=4_000_000):
            return 0, "", ""

        with patch.object(
            media_tools, "_which_tool", new=fake_tools({"ffmpeg": ffmpeg})
        ), patch.object(media_tools, "_run", new=no_output_run):
            expect_error("no_text", lambda: extract_media(video, "subtitles"))

        with patch.object(media_tools, "_which_tool", new=lambda name: None):
            expect_error("missing_tool", lambda: extract_media(video, "subtitles"))


def test_transcription() -> None:
    with tempfile.TemporaryDirectory(prefix="zhiji-media-test-") as directory:
        root = Path(directory)
        media = root / "recording.m4a"
        media.write_bytes(b"audio")
        model = root / "ggml-model.bin"
        model.write_bytes(b"model")
        ffmpeg = "C:/trusted/ffmpeg.exe"
        whisper = "C:/trusted/whisper-cli.exe"
        calls: list[list[str]] = []

        def fake_run(command, *, timeout, workdir=None, output_limit=4_000_000):
            calls.append(list(command))
            if command[0] == ffmpeg:
                Path(command[-1]).write_bytes(b"RIFF" + b"\0" * 32)
                return 0, "", ""
            return 0, " 转写文本 \n", ""

        tools = fake_tools({"ffmpeg": ffmpeg, "whisper-cli": whisper})
        with patch.object(media_tools, "_which_tool", new=tools), patch.object(
            media_tools, "_run", new=fake_run
        ), patch.dict(os.environ, {"ZHIJI_WHISPER_MODEL": str(model)}):
            assert extract_media(media, "transcribe") == "转写文本"

        assert len(calls) == 2
        encode = calls[0]
        assert encode[0] == ffmpeg
        assert encode[encode.index("-protocol_whitelist") + 1] == "file"
        assert encode[encode.index("-i") + 1] == str(media.resolve())
        assert encode[encode.index("-t") + 1] == str(MAX_MEDIA_SECONDS)
        assert encode[encode.index("-vn") + 1] == "-ac"
        assert encode[encode.index("-ac") + 1] == "1"
        assert encode[encode.index("-ar") + 1] == "16000"
        assert encode[encode.index("-c:a") + 1] == "pcm_s16le"
        assert encode[encode.index("-f") + 1] == "wav"
        run = calls[1]
        assert run[:3] == [whisper, "-m", str(model.resolve())]
        assert run[run.index("-f") + 1].endswith("audio.wav")
        assert run[-3:] == ["-l", "auto", "-nt"]

        def empty_run(command, *, timeout, workdir=None, output_limit=4_000_000):
            if command[0] == ffmpeg:
                Path(command[-1]).write_bytes(b"RIFF" + b"\0" * 32)
                return 0, "", ""
            return 0, " \n", ""

        with patch.object(media_tools, "_which_tool", new=tools), patch.object(
            media_tools, "_run", new=empty_run
        ), patch.dict(os.environ, {"ZHIJI_WHISPER_MODEL": str(model)}):
            expect_error("no_text", lambda: extract_media(media, "transcribe"))

        with patch.object(media_tools, "_which_tool", new=tools), patch.object(
            media_tools, "_run", new=fake_run
        ), patch.dict(os.environ, {"ZHIJI_WHISPER_MODEL": ""}):
            expect_error("missing_model", lambda: extract_media(media, "transcribe"))

        with patch.object(media_tools, "_which_tool", new=tools), patch.object(
            media_tools, "_run", new=fake_run
        ), patch.dict(os.environ, {"ZHIJI_WHISPER_MODEL": "relative-model.bin"}):
            expect_error("missing_model", lambda: extract_media(media, "transcribe"))

        with patch.object(
            media_tools, "_which_tool", new=fake_tools({"ffmpeg": ffmpeg})
        ), patch.object(media_tools, "_run", new=fake_run), patch.dict(
            os.environ, {"ZHIJI_WHISPER_MODEL": str(model)}
        ):
            expect_error("missing_tool", lambda: extract_media(media, "transcribe"))


def main() -> None:
    tests = [
        test_tools_status,
        test_tool_resolution_ignores_cwd,
        test_process_flags,
        test_process_limits,
        test_image_ocr_command_and_limits,
        test_pdf_ocr_pages,
        test_subtitle_extraction,
        test_transcription,
    ]
    for test in tests:
        test()
        print(f"ok {test.__name__}")
    print("PASS media tools adapter")


if __name__ == "__main__":
    main()
