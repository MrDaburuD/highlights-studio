#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Сопоставление времени стрима (шкала output.mp4) с файлами, записанными кусками:
gameplay_1.mkv, gameplay_2.mkv, webcam_1.mkv, webcam_2.mkv.

Предполагается, что куски идут подряд и вместе дают ту же шкалу времени,
что и output.mp4. offset сдвигает шкалу: время_в_кусках = время_стрима + offset.
"""

import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path


def probe_media(path):
    """Параметры файла через ffprobe: длительность, размер, частота кадров, аудио."""

    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries",
            "format=duration:stream=codec_type,width,height,r_frame_rate,"
            "sample_rate,channels",
            "-of", "json", str(path),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )

    if result.returncode != 0:
        sys.exit(f"ffprobe не смог прочитать {path}:\n{result.stderr}")

    data = json.loads(result.stdout)
    streams = data.get("streams", [])

    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_all = [s for s in streams if s.get("codec_type") == "audio"]
    audio = audio_all[0] if audio_all else None

    try:
        duration = float(data["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        sys.exit(
            f"У файла {path} не определилась длительность "
            "(повреждённый или недописанный контейнер?)."
        )

    info = {
        "path": Path(path),
        "duration": duration,
        "has_video": video is not None,
        "has_audio": audio is not None,
        "audio_streams": len(audio_all),
        "width": int(video["width"]) if video else 0,
        "height": int(video["height"]) if video else 0,
        "fps": Fraction(0),
        "audio_rate": int(audio["sample_rate"]) if audio else 0,
        "audio_channels": int(audio["channels"]) if audio else 0,
    }

    if video:
        try:
            fps = Fraction(video.get("r_frame_rate", "0/1"))
        except (ValueError, ZeroDivisionError):
            fps = Fraction(0)

        info["fps"] = fps if fps > 0 else Fraction(30)

    return info


class PartMap:
    """Файлы-куски, идущие подряд."""

    def __init__(self, paths, offset=0.0):
        if not paths:
            raise ValueError("Не заданы файлы-куски.")

        self.offset = float(offset)
        self.parts = [probe_media(path) for path in paths]

        position = 0.0
        self.bounds = []

        for part in self.parts:
            self.bounds.append((position, position + part["duration"]))
            position += part["duration"]

        self.total = position

    def boundaries(self):
        """Границы кусков на шкале стрима (без крайних 0 и конца)."""
        return [b[1] - self.offset for b in self.bounds[:-1]]

    def at(self, stream_time):
        """(индекс куска, информация, локальное время) для момента стрима."""

        local = stream_time + self.offset

        for index, (start, end) in enumerate(self.bounds):
            if local < end or index == len(self.bounds) - 1:
                return index, self.parts[index], max(0.0, local - start)

        raise RuntimeError("недостижимо")


def split_interval(start, end, *maps):
    """
    Делит интервал стрима [start, end] там, где у любой из карт кончается кусок.
    Возвращает список (a, b).
    """

    points = {start, end}

    for part_map in maps:
        for boundary in part_map.boundaries():
            if start < boundary < end:
                points.add(boundary)

    ordered = sorted(points)

    return [
        (a, b) for a, b in zip(ordered, ordered[1:]) if b - a > 0.05
    ]
