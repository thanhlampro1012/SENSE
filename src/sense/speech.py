"""Đọc to một câu tiếng Việt bằng giọng có sẵn của Windows, không cần thư viện hay mạng.

Câu đã đọc một lần được cất thành file WAV trong thư mục dữ liệu, nên lần sau phát ra ngay.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import itertools
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Callable, Optional
import wave

IS_WINDOWS = sys.platform.startswith("win")

_turn = itertools.count(1)

NO_VOICE = (
    "Windows chưa có giọng đọc tiếng Việt nên chỉ hiện chữ. "
    "Thêm giọng trong Cài đặt Windows, mục Thời gian và ngôn ngữ, Giọng nói."
)

# Câu và đường dẫn đi qua biến môi trường, không ghép vào mã lệnh.
_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:SENSE_SAY))
$out = $env:SENSE_WAV
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.DataReader, Windows.Storage.Streams, ContentType = WindowsRuntime]
$voice = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices | Where-Object { $_.Language -like 'vi*' } | Select-Object -First 1
if ($null -eq $voice) { exit 3 }
$as = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
function Wait-Op($op, $type) { $t = $as.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(); $t.Result }
$tts = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
$tts.Voice = $voice
$stream = Wait-Op ($tts.SynthesizeTextToStreamAsync($text)) ([Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
$reader = New-Object Windows.Storage.Streams.DataReader ($stream.GetInputStreamAt(0))
$null = Wait-Op ($reader.LoadAsync([uint32]$stream.Size)) ([uint32])
$bytes = New-Object byte[] ([int]$stream.Size)
$reader.ReadBytes($bytes)
[IO.File]::WriteAllBytes($out, $bytes)
"""


def voice_cache_dir() -> Path:
    root = os.environ.get("APPDATA") or str(Path.home())
    return Path(root) / "SENSE" / "voice"


def cached_wav(text: str) -> Path:
    name = hashlib.sha1(" ".join(text.split()).encode("utf-8")).hexdigest()[:20]
    return voice_cache_dir() / f"{name}.wav"


def synthesize(text: str, timeout: float = 20.0) -> Optional[Path]:
    """Tạo file WAV cho câu nói. Trả `None` nếu máy không có giọng tiếng Việt hoặc không đọc được."""
    clean = " ".join(str(text).split())[:400]
    if not clean or not IS_WINDOWS:
        return None
    wav = cached_wav(clean)
    if wav.is_file() and wav.stat().st_size > 1000:
        return wav
    part = wav.with_suffix(".part")
    try:
        wav.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["SENSE_SAY"] = base64.b64encode(clean.encode("utf-8")).decode("ascii")
        env["SENSE_WAV"] = str(part)
        code = base64.b64encode(_SCRIPT.encode("utf-16-le")).decode("ascii")
        done = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", code],
            env=env,
            timeout=timeout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if done.returncode != 0 or not part.is_file() or part.stat().st_size < 1000:
            return None
        part.replace(wav)
        return wav
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        try:
            part.unlink()
        except OSError:
            pass


def wav_seconds(wav: Path) -> float:
    try:
        with wave.open(str(wav), "rb") as handle:
            return handle.getnframes() / float(max(1, handle.getframerate()))
    except (OSError, EOFError, wave.Error):
        return 0.0


def _play(wav: Path) -> None:
    """Phát hết file. Dùng MCI thay cho PlaySound để tiếng báo của SENSE không cắt ngang câu nói."""
    send = ctypes.windll.winmm.mciSendStringW
    alias = f"sense{next(_turn)}"
    if send(f'open "{wav}" type waveaudio alias {alias}', None, 0, None) == 0:
        send(f"play {alias} wait", None, 0, None)
        send(f"close {alias}", None, 0, None)


def say(text: str, on_start: Optional[Callable[[float], None]] = None) -> None:
    """Đọc câu ở luồng nền. `on_start` nhận số giây của câu, hoặc 0 khi máy không đọc được."""

    def work() -> None:
        wav = synthesize(text)
        length = wav_seconds(wav) if wav is not None else 0.0
        if on_start is not None:
            on_start(length)
        if wav is not None and length > 0.0:
            _play(wav)

    threading.Thread(target=work, name="sense-say", daemon=True).start()
