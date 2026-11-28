#!/usr/bin/env python3

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np


def db(value):
    return 20.0 * math.log10(max(float(value), 1e-8))


def read_audio(path, sample_rate, window_seconds):
    """
    Декодирует аудио через FFmpeg в mono float32.
    Читает поток небольшими порциями, не загружая весь файл в RAM.
    """

    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel", "error",
        "-i", str(path),
        "-vn",
        "-ac", "1",
        "-ar", str(sample_rate),
        "-f", "f32le",
        "-acodec", "pcm_f32le",
        "pipe:1",
    ]

    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    window_samples = round(sample_rate * window_seconds)
    bytes_per_window = window_samples * 4

    levels = []
    peaks = []
    index = 0

    try:
        while True:
            raw = process.stdout.read(bytes_per_window)

            if not raw:
                break

            samples = np.frombuffer(raw, dtype="<f4")

            if len(samples) == 0:
                break

            rms = np.sqrt(np.mean(samples ** 2))
            peak = np.max(np.abs(samples))

            levels.append(db(rms))
            peaks.append(db(peak))

            index += 1

            if index % 2000 == 0:
                print(
                    f"\rПроанализировано окон: {index}",
                    end="",
                    flush=True,
                )

        process.stdout.close()
        stderr = process.stderr.read().decode(
            "utf-8", errors="replace"
        )
        return_code = process.wait()

        if return_code != 0:
            raise RuntimeError(
                f"FFmpeg завершился с кодом {return_code}:\n{stderr}"
            )

    finally:
        if process.poll() is None:
            process.kill()
            process.wait()

    print()

    return np.array(levels), np.array(peaks)



def calculate_features(
    levels,
    peaks,
    window_seconds,
    baseline_window,
):
    """
    Рассчитывает локальный фон, исключая цифровую тишину.
    """

    noise_floor_db = -55.0

    radius = max(
        1,
        round(baseline_window / window_seconds / 2),
    )

    result = []

    for i in range(len(levels)):
        left = max(0, i - radius)
        right = min(len(levels), i + radius + 1)

        local_levels = levels[left:right]

        # Исключаем тишину из расчёта обычной громкости.
        active_levels = local_levels[
            local_levels > noise_floor_db
        ]

        if len(active_levels):
            baseline = float(np.percentile(active_levels, 75))
        else:
            baseline = noise_floor_db

        current = float(levels[i])
        previous = float(levels[i - 1]) if i > 0 else current

        if current > noise_floor_db:
            relative = current - baseline
        else:
            relative = 0.0

        # Не считаем переход из тишины в речь резким звуковым событием.
        if current > noise_floor_db and previous > noise_floor_db:
            change = current - previous
        else:
            change = 0.0

        result.append({
            "start": round(i * window_seconds, 3),
            "end": round((i + 1) * window_seconds, 3),
            "rms_db": round(current, 2),
            "peak_db": round(float(peaks[i]), 2),
            "baseline_db": round(baseline, 2),
            "relative_db": round(float(relative), 2),
            "change_db": round(float(change), 2),
        })

    return result



def build_events(
    windows,
    spike_threshold,
    change_threshold,
    silence_threshold,
    min_silence,
    merge_gap,
):
    """
    Объединяет соседние окна в звуковые события.
    """

    noise_floor_db = -55.0

    event_windows = {
        "volume_spike": [],
        "abrupt_change": [],
        "silence": [],
    }

    for i, w in enumerate(windows):

        if (
            w["relative_db"] >= spike_threshold
            and w["rms_db"] >= -45
            and w["baseline_db"] > noise_floor_db
        ):
            event_windows["volume_spike"].append(i)

        if (
            w["change_db"] >= change_threshold
            and w["rms_db"] >= -45
            and w["baseline_db"] > noise_floor_db
        ):
            event_windows["abrupt_change"].append(i)

        if w["rms_db"] <= silence_threshold:
            event_windows["silence"].append(i)

    events = []

    window_seconds = (
        windows[0]["end"] - windows[0]["start"]
    )

    for event_type, indices in event_windows.items():

        if not indices:
            continue

        groups = []
        current = [indices[0]]

        for index in indices[1:]:
            previous = current[-1]
            gap = (index - previous - 1) * window_seconds

            if gap <= merge_gap:
                current.append(index)
            else:
                groups.append(current)
                current = [index]

        groups.append(current)

        for group in groups:
            first = windows[group[0]]
            last = windows[group[-1]]

            start = first["start"]
            end = last["end"]
            duration = end - start

            if event_type == "silence" and duration < min_silence:
                continue

            selected = [windows[i] for i in group]

            event = {
                "start": round(start, 3),
                "end": round(end, 3),
                "duration": round(duration, 3),
                "type": event_type,
            }

            if event_type == "volume_spike":
                event["max_relative_db"] = max(
                    w["relative_db"] for w in selected
                )
                event["max_rms_db"] = max(
                    w["rms_db"] for w in selected
                )

            elif event_type == "abrupt_change":
                event["max_change_db"] = max(
                    w["change_db"] for w in selected
                )

            elif event_type == "silence":
                event["min_rms_db"] = min(
                    w["rms_db"] for w in selected
                )

            events.append(event)

    events.sort(key=lambda x: x["start"])

    return events


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--input",
        required=True,
        help="WAV-файл с микрофоном (лучше моно, 16 кГц)",
    )

    parser.add_argument(
        "--output",
        default="analysis/audio_features.json",
    )

    parser.add_argument(
        "--sample-rate",
        type=int,
        default=16000,
    )

    parser.add_argument(
        "--window",
        type=float,
        default=0.25,
    )

    parser.add_argument(
        "--baseline",
        type=float,
        default=10.0,
    )

    parser.add_argument(
        "--spike-threshold",
        type=float,
        default=8.0,
    )

    parser.add_argument(
        "--change-threshold",
        type=float,
        default=10.0,
    )

    parser.add_argument(
        "--silence-threshold",
        type=float,
        default=-50.0,
    )

    parser.add_argument(
        "--min-silence",
        type=float,
        default=0.75,
    )

    parser.add_argument(
        "--merge-gap",
        type=float,
        default=0.5,
    )

    args = parser.parse_args()

    source = Path(args.input)
    output = Path(args.output)

    if not source.exists():
        sys.exit(f"Файл не найден: {source}")

    if args.window <= 0 or args.baseline <= 0:
        sys.exit("Размер окна и baseline должны быть больше нуля.")

    print("Источник:", source)
    print("Размер окна:", args.window, "сек.")
    print("Локальный baseline:", args.baseline, "сек.")
    print("Декодирование аудио через FFmpeg...")

    levels, peaks = read_audio(
        source,
        args.sample_rate,
        args.window,
    )

    if len(levels) == 0:
        sys.exit("Не удалось прочитать аудио.")

    print("Окон получено:", len(levels))

    windows = calculate_features(
        levels,
        peaks,
        args.window,
        args.baseline,
    )

    events = build_events(
        windows,
        args.spike_threshold,
        args.change_threshold,
        args.silence_threshold,
        args.min_silence,
        args.merge_gap,
    )

    output.parent.mkdir(parents=True, exist_ok=True)

    result = {
        "version": 1,
        "timeline": "audio",
        "source": str(source),
        "sample_rate": args.sample_rate,
        "window_seconds": args.window,
        "baseline_window_seconds": args.baseline,
        "duration": round(
            windows[-1]["end"], 3
        ),
        "total_windows": len(windows),
        "events": events,
        "windows": windows,
    }

    with output.open("w", encoding="utf-8") as f:
        json.dump(
            result,
            f,
            ensure_ascii=False,
            indent=2,
        )

    print("\nАнализ завершён.")
    print("Длительность:", result["duration"], "сек.")
    print("Всего окон:", len(windows))
    print("Найдено событий:", len(events))

    for event_type in (
        "volume_spike",
        "abrupt_change",
        "silence",
    ):
        count = sum(
            e["type"] == event_type for e in events
        )
        print(f"  {event_type}: {count}")

    print("\nРезультат:", output)


if __name__ == "__main__":
    main()
