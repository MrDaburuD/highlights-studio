#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Проверка файлов-кусков: игра (картинка + звук игры) и вебка (картинка + микрофон).

  python probe_parts.py --game-parts game_3.mkv --cam-parts webcam_3.mkv
  python probe_parts.py ... --total-only     # печатает только длительность в секундах
"""

import argparse
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from source_map import probe_media  # noqa: E402


def fmt(seconds):
    total = int(round(seconds))
    return f"{total // 3600:d}:{total % 3600 // 60:02d}:{total % 60:02d} ({seconds:.1f} сек.)"


def describe(label, paths):
    infos = []

    for path in paths:
        if not Path(path).is_file():
            sys.exit(f"Не найден файл: {path}")

        info = probe_media(path)
        infos.append(info)

        print(f"{label}: {path}")
        print(
            f"  {info['width']}x{info['height']} {float(info['fps']):.2f} fps, "
            f"длительность {fmt(info['duration'])}"
        )
        print(
            f"  аудиопотоков: {info['audio_streams']}"
            + (f" ({info['audio_rate']} Гц, каналов {info['audio_channels']})"
               if info["has_audio"] else "")
        )

    return infos


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--game-parts", nargs="+", required=True)
    parser.add_argument("--cam-parts", nargs="+", required=True)
    parser.add_argument("--mic-stream", type=int, default=0,
                        help="номер аудиопотока микрофона в файлах вебки")
    parser.add_argument("--total-only", action="store_true")
    args = parser.parse_args()

    if args.total_only:
        total = sum(probe_media(p)["duration"] for p in args.game_parts)
        print(f"{total:.3f}")
        return

    game = describe("Игра ", args.game_parts)
    print()
    cam = describe("Вебка", args.cam_parts)

    problems = []

    for info in game:
        if not info["has_video"]:
            problems.append(f"В {info['path']} нет видео.")

    for info in cam:
        if not info["has_video"]:
            problems.append(f"В {info['path']} нет видео.")

        if info["audio_streams"] <= args.mic_stream:
            problems.append(
                f"В {info['path']} нет аудиопотока №{args.mic_stream} "
                "(микрофон берётся из файла вебки)."
            )

    game_total = sum(i["duration"] for i in game)
    cam_total = sum(i["duration"] for i in cam)

    print()
    print(f"Суммарно: игра {fmt(game_total)}, вебка {fmt(cam_total)}")

    if abs(game_total - cam_total) > 2.0:
        print(
            f"ВНИМАНИЕ: длительности игры и вебки различаются на "
            f"{cam_total - game_total:+.1f} сек. Если записи шли параллельно, "
            "возможна рассинхронизация (подстройка: CAM_OFFSET)."
        )

    if not any(i["has_audio"] for i in game):
        print("ВНИМАНИЕ: в файлах игры нет звука, в клипах будет только микрофон.")

    if problems:
        sys.exit("\n".join(problems))


if __name__ == "__main__":
    main()
