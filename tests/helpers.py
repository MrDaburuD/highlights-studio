"""Общие помощники для тестов: пути, импорт скриптов, синтетические видео."""

import importlib.machinery
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def load_script(filename, module_name):
    """Импорт файла из scripts/ по имени (в том числе .pyw)."""

    loader = importlib.machinery.SourceFileLoader(module_name, str(SCRIPTS / filename))
    spec = importlib.util.spec_from_loader(module_name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def make_video(path, seconds, size, fps, tone, pattern="testsrc2"):
    """Короткое тестовое видео с тоном, нужно для интеграционных тестов."""

    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"{pattern}=s={size}:r={fps}:d={seconds}",
            "-f", "lavfi", "-i", f"sine=f={tone}:r=48000:d={seconds}",
            "-c:v", "libx264", "-preset", "ultrafast",
            "-c:a", "aac", "-shortest", str(path),
        ],
        check=True,
    )
