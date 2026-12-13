"""Verify the built-in Windows OCR fallback with a generated English sample."""

from __future__ import annotations

import base64
import os
import subprocess
import tempfile
from pathlib import Path

import windows_ocr

_KEYWORDS = ("WINDOWS", "OCR", "SAMPLE", "2026")

_GENERATE_SCRIPT = r"""$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Drawing
$bitmap = New-Object System.Drawing.Bitmap 1200, 300
$graphics = [System.Drawing.Graphics]::FromImage($bitmap)
try {
    $graphics.Clear([System.Drawing.Color]::White)
    $font = New-Object System.Drawing.Font 'Segoe UI', 48, ([System.Drawing.FontStyle]::Bold)
    try {
        $graphics.DrawString('WINDOWS OCR SAMPLE 2026', $font, [System.Drawing.Brushes]::Black, 40, 100)
        $bitmap.Save($env:ZHIJI_OCR_SAMPLE, [System.Drawing.Imaging.ImageFormat]::Png)
    } finally {
        $font.Dispose()
    }
} finally {
    $graphics.Dispose()
    $bitmap.Dispose()
}
"""


def _generate_sample(path: Path, directory: Path) -> bool:
    powershell = windows_ocr._powershell_path()
    if powershell is None:
        return False
    encoded = base64.b64encode(_GENERATE_SCRIPT.encode("utf-16-le")).decode("ascii")
    environment = dict(os.environ)
    environment["ZHIJI_OCR_SAMPLE"] = str(path)
    try:
        completed = subprocess.run(
            [
                str(powershell),
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                encoded,
            ],
            cwd=directory,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return False
    return completed.returncode == 0


def test_recognize_generated_sample() -> None:
    if os.name != "nt":
        print("SKIP Windows OCR requires Windows", flush=True)
        return
    if not windows_ocr.available():
        print("SKIP Windows OCR engine or recognizer language is not installed", flush=True)
        return
    with tempfile.TemporaryDirectory(prefix="zhiji-windows-ocr-test-") as temporary:
        directory = Path(temporary)
        sample = directory / "sample.png"
        if not _generate_sample(sample, directory) or not sample.is_file():
            print("SKIP System.Drawing sample generation is not available", flush=True)
            return
        text = windows_ocr.recognize(sample)
        missing = [keyword for keyword in _KEYWORDS if keyword not in text.upper()]
        assert not missing, (missing, text)
        print("PASS built-in Windows OCR recognised a generated English sample", flush=True)
        print(text, flush=True)


def main() -> None:
    test_recognize_generated_sample()
    print("PASS windows OCR adapter")


if __name__ == "__main__":
    main()
