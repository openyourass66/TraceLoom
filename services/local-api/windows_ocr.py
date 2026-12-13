"""Recognize text with the OCR engine built into Windows.

The engine is ``Windows.Media.Ocr.OcrEngine``. It is driven by the system
Windows PowerShell 5.1 executable through a fixed script. The image path and
the result path are passed only through the child environment, so no caller
value is ever interpolated into the script or the command line.

The engine prefers Simplified Chinese, then any other language installed for
Windows OCR (English on the systems this fallback targets). Temporary files are
removed after every call and no network access is performed.
"""

from __future__ import annotations

import base64
import os
import subprocess
import tempfile
from functools import cache
from pathlib import Path

PROBE_TIMEOUT_SECONDS = 20.0
RECOGNIZE_TIMEOUT_SECONDS = 60.0

# Only these variables are forwarded to the child process. None of them can
# alter the fixed script; the image and result paths are added explicitly.
_ENVIRONMENT_NAMES = (
    "APPDATA",
    "LOCALAPPDATA",
    "SystemDrive",
    "SystemRoot",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "windir",
)

_PROBE_SCRIPT = r"""$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
if ([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages.Count -gt 0) { '1' } else { '0' }
"""

_OCR_SCRIPT = r"""$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime | Out-Null
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($operation, $resultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($resultType)
    $task = $asTask.Invoke($null, @($operation))
    $task.Wait(-1) | Out-Null
    $task.Result
}
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.IRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
$available = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages)
$engine = $null
foreach ($tag in @('zh-Hans-CN','zh-Hans','zh-CN','zh','en-US','en')) {
    foreach ($language in $available) {
        if ([string]::Equals($language.LanguageTag, $tag, [System.StringComparison]::OrdinalIgnoreCase)) {
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
            if ($null -ne $engine) { break }
        }
    }
    if ($null -ne $engine) { break }
}
if ($null -eq $engine -and $available.Count -gt 0) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($available[0])
}
if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}
if ($null -eq $engine) { exit 2 }
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:ZHIJI_OCR_IMAGE)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
try {
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    if ($decoder.PixelWidth -gt [Windows.Media.Ocr.OcrEngine]::MaxImageDimension -or
        $decoder.PixelHeight -gt [Windows.Media.Ocr.OcrEngine]::MaxImageDimension) { exit 3 }
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    [System.IO.File]::WriteAllText($env:ZHIJI_OCR_OUTPUT, $result.Text, (New-Object System.Text.UTF8Encoding $false))
} finally {
    $stream.Dispose()
}
exit 0
"""


def _powershell_path() -> Path | None:
    if os.name != "nt":
        return None
    root = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    try:
        candidate = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        return candidate if candidate.is_file() else None
    except (OSError, ValueError):
        return None


def _environment() -> dict[str, str]:
    names = {name.upper() for name in _ENVIRONMENT_NAMES}
    return {name: value for name, value in os.environ.items() if name.upper() in names}


def _command(script: str) -> list[str]:
    executable = _powershell_path()
    if executable is None:
        raise ValueError("Windows OCR is not available")
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return [
        str(executable),
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-EncodedCommand",
        encoded,
    ]


def _invoke(
    script: str,
    environment: dict[str, str],
    timeout: float,
    *,
    capture: bool,
) -> subprocess.CompletedProcess[bytes]:
    with tempfile.TemporaryDirectory(prefix="zhiji-windows-ocr-") as directory:
        try:
            return subprocess.run(
                _command(script),
                cwd=directory,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
                timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise ValueError("Windows OCR timed out") from None
        except (OSError, ValueError):
            raise ValueError("Windows OCR failed") from None


@cache
def available() -> bool:
    """Return whether this machine can run the built-in OCR engine."""

    if _powershell_path() is None:
        return False
    try:
        completed = _invoke(
            _PROBE_SCRIPT, _environment(), PROBE_TIMEOUT_SECONDS, capture=True
        )
    except ValueError:
        return False
    return completed.returncode == 0 and completed.stdout.strip() == b"1"


def recognize(path: Path) -> str:
    """Return the text recognised in the image at ``path``.

    The returned text is normalised to ``\\n`` line endings and stripped. All
    failures raise ``ValueError`` and never include the image path.
    """

    if not available():
        raise ValueError("Windows OCR is not available")
    try:
        source = Path(path).resolve(strict=True)
    except (OSError, RuntimeError, TypeError, ValueError):
        raise ValueError("Windows OCR failed") from None
    if not source.is_file():
        raise ValueError("Windows OCR failed")

    with tempfile.TemporaryDirectory(prefix="zhiji-windows-ocr-") as directory:
        result_path = Path(directory) / "text"
        environment = _environment()
        environment["ZHIJI_OCR_IMAGE"] = str(source)
        environment["ZHIJI_OCR_OUTPUT"] = str(result_path)
        completed = _invoke(_OCR_SCRIPT, environment, RECOGNIZE_TIMEOUT_SECONDS, capture=False)
        if completed.returncode != 0 or not result_path.is_file():
            raise ValueError("Windows OCR failed")
        try:
            text = result_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            raise ValueError("Windows OCR failed") from None

    value = text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return value


__all__ = ["available", "recognize"]
