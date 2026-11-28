#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Выбор клипов для TikTok / Shorts из уже выбранных хайлайтов.

- берёт лучшие по оценке отбора;
- слишком длинные клипы обрезает до --max-duration вокруг ядра момента;
- сохраняет выбранные клипы в хронологическом порядке.

Результат имеет ту же структуру, что и expanded_candidates.json,
поэтому подходит для render_clips.py vertical и make_resolve_project.py.
"""

import argparse
import json
import sys
from pathlib import Path


def rank_of(candidate):
    """Оценка клипа: итог отбора, иначе score из поиска кандидатов."""

    selection = candidate.get("auto_selection") or {}

    for key in ("final_selection_score", "rank_score"):
        if selection.get(key) is not None:
            return float(selection[key])

    return float(candidate.get("score") or 0)


def trim_to_max(candidate, max_duration):
    """Возвращает (клип, был_ли_обрезан). Окно центрируется на ядре момента."""

    start = float(candidate["start"])
    end = float(candidate["end"])

    if end - start <= max_duration:
        return candidate, False

    core_start = candidate.get("core_start_audio")
    core_end = candidate.get("core_end_audio")

    if core_start is not None and core_end is not None:
        center = (float(core_start) + float(core_end)) / 2
    else:
        center = (start + end) / 2

    new_start = min(max(center - max_duration / 2, start), end - max_duration)
    new_end = new_start + max_duration

    result = dict(candidate)
    result["start_before_trim"] = start
    result["end_before_trim"] = end
    result["start"] = round(new_start, 2)
    result["end"] = round(new_end, 2)
    result["duration"] = round(new_end - new_start, 2)

    return result, True


def pick(candidates, count, min_count, max_count, max_duration, min_duration):
    """Лучшие клипы для TikTok, в хронологическом порядке."""

    count = max(min_count, min(max_count, count))

    prepared = []

    for candidate in candidates:
        trimmed, was_trimmed = trim_to_max(candidate, max_duration)

        if float(trimmed["end"]) - float(trimmed["start"]) < min_duration:
            continue

        trimmed = dict(trimmed)
        trimmed["tiktok_rank"] = round(rank_of(trimmed), 2)
        trimmed["tiktok_trimmed"] = was_trimmed
        prepared.append(trimmed)

    prepared.sort(key=lambda item: item["tiktok_rank"], reverse=True)
    chosen = prepared[:count]
    chosen.sort(key=lambda item: item["start"])

    return chosen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--count", type=int, default=8)
    parser.add_argument("--min-count", type=int, default=5)
    parser.add_argument("--max-count", type=int, default=10)
    parser.add_argument("--max-duration", type=float, default=60.0)
    parser.add_argument("--min-duration", type=float, default=8.0)
    args = parser.parse_args()

    source = Path(args.input)

    if not source.is_file():
        sys.exit(f"Не найден файл: {source}")

    data = json.loads(source.read_text(encoding="utf-8-sig"))
    candidates = data.get("candidates") or []

    if not candidates:
        sys.exit("В списке хайлайтов нет клипов.")

    chosen = pick(
        candidates, args.count, args.min_count, args.max_count,
        args.max_duration, args.min_duration,
    )

    if len(chosen) < args.min_count:
        print(
            f"ВНИМАНИЕ: подходящих клипов для TikTok только {len(chosen)} "
            f"(нужно минимум {args.min_count}).",
            file=sys.stderr,
        )

    if not chosen:
        sys.exit("Не удалось выбрать ни одного клипа для TikTok.")

    result = dict(data)
    result["candidates"] = chosen
    result["total_candidates"] = len(chosen)
    result["tiktok_selection"] = {
        "requested": args.count,
        "max_duration": args.max_duration,
        "min_duration": args.min_duration,
    }

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"Клипов для TikTok: {len(chosen)} из {len(candidates)}")

    for item in chosen:
        mark = " (обрезан)" if item["tiktok_trimmed"] else ""
        print(
            f"  {item['id']}: {item['start']:.1f}–{item['end']:.1f} "
            f"({item['end'] - item['start']:.1f} сек.), "
            f"оценка {item['tiktok_rank']}{mark}"
        )


if __name__ == "__main__":
    main()
