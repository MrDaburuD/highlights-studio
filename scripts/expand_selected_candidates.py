#!/usr/bin/env python3
import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def candidate_ids(item):
    return list(item.get("merged_ids") or [item.get("id", "unknown")])


def merge_pair(a, b):
    ids = list(dict.fromkeys(candidate_ids(a) + candidate_ids(b)))

    result = dict(a)
    result["id"] = "candidate_" + "_".join(
        i.replace("candidate_", "") for i in ids
    )
    result["merged_ids"] = ids
    result["merged_after_expansion"] = True

    result["start"] = min(a["start"], b["start"])
    result["end"] = max(a["end"], b["end"])
    result["original_start"] = min(a["original_start"], b["original_start"])
    result["original_end"] = max(a["original_end"], b["original_end"])
    result["score"] = max(a.get("score", 0), b.get("score", 0))

    text_a = str(a.get("text") or "").strip()
    text_b = str(b.get("text") or "").strip()

    if text_b and text_b not in text_a:
        result["text"] = f"{text_a} {text_b}".strip()

    for field in ("signals", "sources", "reasons"):
        result[field] = list(dict.fromkeys(
            (a.get(field) or []) + (b.get(field) or [])
        ))

    return result


def merge_overlaps(items):
    """
    После расширения границ соседние клипы могут пересекаться,
    и тогда один и тот же фрагмент попадает в итоговое видео дважды.
    Пересекающиеся клипы объединяются в один непрерывный эпизод.
    """

    items = sorted(items, key=lambda item: (item["start"], item["end"]))

    result = []

    for item in items:
        if result and item["start"] < result[-1]["end"]:
            result[-1] = merge_pair(result[-1], item)
        else:
            result.append(item)

    for item in result:
        item["duration"] = round(item["end"] - item["start"], 2)

    merged_ids = [
        item["id"] for item in result
        if item.get("merged_after_expansion")
    ]

    return result, merged_ids


def main():
    parser = argparse.ArgumentParser(
        description="Расширение границ выбранных хайлайтов"
    )
    parser.add_argument(
        "--input",
        default="analysis/selected_candidates.json",
    )
    parser.add_argument(
        "--output",
        default="analysis/expanded_candidates.json",
    )
    parser.add_argument(
        "--before",
        type=float,
        default=0.0,
        help="Сколько секунд добавить до момента "
             "(find_candidates.py уже добавляет свой контекст)",
    )
    parser.add_argument(
        "--after",
        type=float,
        default=0.0,
        help="Сколько секунд добавить после момента",
    )

    args = parser.parse_args()

    if args.before < 0 or args.after < 0:
        sys.exit("Ошибка: расширение не может быть отрицательным.")

    input_path = ROOT / args.input
    output_path = ROOT / args.output

    if not input_path.exists():
        sys.exit(f"Файл не найден: {input_path}")

    with input_path.open("r", encoding="utf-8-sig") as f:
        data = json.load(f)

    candidates = data.get("candidates")

    if not isinstance(candidates, list) or not candidates:
        sys.exit("Ошибка: список candidates пуст или отсутствует.")

    expanded = []

    for candidate in candidates:
        if "start" not in candidate or "end" not in candidate:
            sys.exit(
                f"Ошибка: у {candidate.get('id', 'кандидата')} "
                "отсутствуют start или end."
            )

        original_start = float(
            candidate.get("original_start", candidate["start"])
        )
        original_end = float(
            candidate.get("original_end", candidate["end"])
        )

        if original_end <= original_start:
            sys.exit(
                f"Ошибка границ у {candidate.get('id', 'кандидата')}."
            )

        item = dict(candidate)
        item["original_start"] = original_start
        item["original_end"] = original_end
        item["start"] = max(0.0, original_start - args.before)
        item["end"] = original_end + args.after

        expanded.append(item)

    expanded, merged_ids = merge_overlaps(expanded)

    result = dict(data)
    result["candidates"] = expanded
    result["total_candidates"] = len(expanded)
    result["expansion"] = {
        "before": args.before,
        "after": args.after,
        "merged_overlapping": merged_ids,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f"Выбрано эпизодов: {len(candidates)}")
    print(f"После обработки:  {len(expanded)}")
    print(f"Расширение: -{args.before} сек. / +{args.after} сек.")
    print(f"Результат: {output_path}")

    if merged_ids:
        print(
            "Пересекающиеся клипы объединены "
            "(иначе один фрагмент попал бы в видео дважды): "
            + ", ".join(merged_ids)
        )

    print("\nПроверка границ:")
    for item in expanded:
        print(
            f"{item.get('id', 'unknown')}: "
            f"{item['original_start']:.2f}–{item['original_end']:.2f}"
            f" → {item['start']:.2f}–{item['end']:.2f}"
            f" ({item['duration']:.1f} сек.)"
        )


if __name__ == "__main__":
    main()
