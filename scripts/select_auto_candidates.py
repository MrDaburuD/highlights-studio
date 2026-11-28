
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Автоматический отбор хайлайтов v3.

Вход:
  analysis/candidates.json
  analysis/llm_review.json (необязательно)

Выход:
  analysis/selected_candidates.json

Изменения v3:
- осторожное объединение кандидатов;
- проверка сходства по review_context и text;
- удаление повторяющихся фрагментов при объединении;
- снижение влияния громкости и ненадёжных сигналов;
- оценка повторов и информативности транскрипта;
- штраф за преимущественно англоязычную расшифровку;
- разнообразие по времени и семействам сигналов.

Все start/end остаются в шкале камеры.
"""

import argparse
import json
import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent

DEFAULT_INPUT = ROOT / "analysis/candidates.json"
DEFAULT_OUTPUT = ROOT / "analysis/selected_candidates.json"


SIGNAL_FAMILIES = {
    "humor": {
        "laughter", "self_irony", "absurdity", "profanity",
    },
    "reaction": {
        "reaction", "surprise", "vocalization",
    },
    "audio_event": {
        "volume_spike",
    },
    "speech_pattern": {
        "repetition",
    },
}

# Громкость намеренно имеет очень небольшой вес.
SIGNAL_WEIGHTS = {
    "laughter": 2.5,
    "self_irony": 2.5,
    "absurdity": 2.0,
    "reaction": 2.0,
    "surprise": 1.8,
    "vocalization": 0.8,
    "repetition": 0.4,
    "profanity": 0.2,
    "volume_spike": 0.25,
}

WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+")
CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
LATIN_RE = re.compile(r"[A-Za-z]")


def load_json(path, required=True):
    path = Path(path)

    if not path.exists():
        if required:
            raise FileNotFoundError(f"Файл не найден: {path}")
        return None

    return json.loads(path.read_text(encoding="utf-8"))


def get_candidates(data):
    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        candidates = data.get("candidates")
        if isinstance(candidates, list):
            return candidates

    raise ValueError("Не удалось найти список кандидатов в JSON.")


def safe_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def get_tokens(text):
    return [
        token.lower()
        for token in WORD_RE.findall(str(text or ""))
        if len(token) > 2
    ]


def token_similarity(text_a, text_b):
    tokens_a = set(get_tokens(text_a))
    tokens_b = set(get_tokens(text_b))

    if not tokens_a or not tokens_b:
        return 0.0

    return len(tokens_a & tokens_b) / len(tokens_a | tokens_b)


def normalize_candidate(candidate, index):
    if not isinstance(candidate, dict):
        return None

    if "start" not in candidate or "end" not in candidate:
        return None

    start = safe_float(candidate.get("start"), -1)
    end = safe_float(candidate.get("end"), -1)

    if start < 0 or end <= start:
        return None

    item = dict(candidate)

    item["id"] = str(
        item.get("id")
        or item.get("candidate_id")
        or f"candidate_{index:03d}"
    )

    item["start"] = start
    item["end"] = end
    item["duration"] = end - start
    item["score"] = safe_float(item.get("score"))

    item["signals"] = list(dict.fromkeys(item.get("signals") or []))
    item["sources"] = list(dict.fromkeys(item.get("sources") or []))
    item["reasons"] = list(dict.fromkeys(item.get("reasons") or []))

    item["text"] = str(item.get("text") or "")
    item["review_context"] = str(item.get("review_context") or "")

    return item


def load_review_map(path):
    data = load_json(path, required=False)

    if not isinstance(data, dict):
        return {}

    result = {}

    for item in data.get("candidates", []):
        if not isinstance(item, dict):
            continue

        candidate_id = item.get("id")

        if candidate_id:
            result[str(candidate_id)] = item

    return result


def review_text(candidate, review_map):
    review = review_map.get(candidate["id"], {})

    return (
        candidate.get("review_context")
        or review.get("transcript_context")
        or candidate.get("text")
        or ""
    )


def remove_duplicate_sentences(text):
    """Удаляет дословно повторяющиеся предложения."""
    parts = re.split(r"(?<=[.!?])\s+", str(text or "").strip())

    result = []
    seen = set()

    for part in parts:
        normalized = " ".join(get_tokens(part))

        if not normalized:
            if part.strip():
                result.append(part.strip())
            continue

        if normalized in seen:
            continue

        seen.add(normalized)
        result.append(part.strip())

    return " ".join(result)


def remove_prefix_overlap(text_a, text_b, min_overlap=4):
    """
    Удаляет повтор на стыке двух транскриптов,
    сохраняя пунктуацию и исходный текст.
    """
    matches_a = list(WORD_RE.finditer(text_a))
    matches_b = list(WORD_RE.finditer(text_b))

    normalized_a = [m.group().lower() for m in matches_a]
    normalized_b = [m.group().lower() for m in matches_b]

    max_len = min(len(normalized_a), len(normalized_b))
    overlap = 0

    for size in range(max_len, min_overlap - 1, -1):
        if normalized_a[-size:] == normalized_b[:size]:
            overlap = size
            break

    if overlap:
        cut_position = matches_b[overlap - 1].end()
        tail = text_b[cut_position:].lstrip(" ,.;:!?—-\n\t")

        if not tail:
            return text_a

        return f"{text_a.rstrip()} {tail}".strip()

    return f"{text_a.rstrip()} {text_b.lstrip()}".strip()


def merge_text(text_a, text_b):
    text_a = str(text_a or "").strip()
    text_b = str(text_b or "").strip()

    if not text_a:
        return remove_duplicate_sentences(text_b)

    if not text_b:
        return remove_duplicate_sentences(text_a)

    if text_b in text_a:
        return remove_duplicate_sentences(text_a)

    if text_a in text_b:
        return remove_duplicate_sentences(text_b)

    combined = remove_prefix_overlap(text_a, text_b)
    return remove_duplicate_sentences(combined)


def merge_candidates(a, b):
    ids = list(a.get("merged_ids", [a["id"]]))
    ids.extend(b.get("merged_ids", [b["id"]]))
    ids = list(dict.fromkeys(ids))

    result = dict(a)

    suffix = "_".join(
        candidate_id.replace("candidate_", "")
        for candidate_id in ids
    )
    result["id"] = "candidate_" + suffix
    result["merged_ids"] = ids

    result["start"] = min(a["start"], b["start"])
    result["end"] = max(a["end"], b["end"])
    result["duration"] = result["end"] - result["start"]

    result["score"] = max(a["score"], b["score"])

    result["core_start_audio"] = min(
        safe_float(a.get("core_start_audio"), a["start"]),
        safe_float(b.get("core_start_audio"), b["start"]),
    )

    result["core_end_audio"] = max(
        safe_float(a.get("core_end_audio"), a["end"]),
        safe_float(b.get("core_end_audio"), b["end"]),
    )

    result["text"] = merge_text(
        a.get("text"),
        b.get("text"),
    )

    result["review_context"] = merge_text(
        a.get("review_context"),
        b.get("review_context"),
    )

    for field in ("signals", "sources", "reasons"):
        result[field] = list(dict.fromkeys(
            (a.get(field) or []) + (b.get(field) or [])
        ))

    result["merged_from"] = ids
    result["category"] = a.get("category") or b.get("category")

    return result


def candidate_text_for_merge(candidate):
    return (
        candidate.get("review_context")
        or candidate.get("text")
        or ""
    )


def should_merge(a, b, merge_gap, boundary_overlap):
    gap = b["start"] - a["end"]

    text_a = candidate_text_for_merge(a)
    text_b = candidate_text_for_merge(b)

    similarity = token_similarity(text_a, text_b)

    signals_a = set(a.get("signals", []))
    signals_b = set(b.get("signals", []))
    common_signals = signals_a & signals_b

    # Небольшое пересечение на границе обычно означает,
    # что два детектора описали один соседний эпизод.
    if -boundary_overlap <= gap <= 0:
        return True, "small_boundary_overlap"

    # Большое пересечение требует подтверждения содержанием.
    if gap < -boundary_overlap:
        if similarity >= 0.12:
            return True, "overlap_similar_transcript"

        if len(common_signals) >= 2:
            return True, "overlap_common_signals"

        return False, None

    if gap > merge_gap:
        return False, None

    if similarity >= 0.18:
        return True, "similar_transcript"

    if len(common_signals) >= 2:
        return True, "common_signals"

    return False, None


def merge_nearby_candidates(
    candidates,
    merge_gap,
    max_duration,
    boundary_overlap,
):
    candidates = sorted(
        candidates,
        key=lambda item: (item["start"], item["end"])
    )

    if not candidates:
        return []

    merged = [dict(candidates[0])]

    for candidate in candidates[1:]:
        previous = merged[-1]

        should, reason = should_merge(
            previous,
            candidate,
            merge_gap,
            boundary_overlap,
        )

        combined_duration = (
            max(previous["end"], candidate["end"])
            - min(previous["start"], candidate["start"])
        )

        if should and combined_duration <= max_duration:
            combined = merge_candidates(previous, candidate)

            reasons = list(combined.get("merge_reasons", []))
            reasons.append(reason)
            combined["merge_reasons"] = list(dict.fromkeys(reasons))

            merged[-1] = combined

            print(
                f"Объединены: {previous['id']} + "
                f"{candidate['id']} -> {combined['id']} "
                f"({combined_duration:.2f} сек.; {reason})"
            )
        else:
            merged.append(dict(candidate))

    return merged


def get_signal_families(signals):
    return {
        family
        for family, members in SIGNAL_FAMILIES.items()
        if set(signals) & members
    }


def transcript_metrics(transcript):
    words = WORD_RE.findall(str(transcript or ""))
    tokens = [word.lower() for word in words]

    if not tokens:
        return {
            "word_count": 0,
            "unique_ratio": 0.0,
            "repeat_ratio": 0.0,
            "cyrillic_ratio": 0.0,
            "latin_ratio": 0.0,
        }

    unique_ratio = len(set(tokens)) / len(tokens)

    # Оцениваем долю кириллических и латинских слов.
    cyrillic_words = sum(bool(CYRILLIC_RE.search(w)) for w in words)
    latin_words = sum(
        bool(LATIN_RE.search(w)) and not CYRILLIC_RE.search(w)
        for w in words
    )

    total = max(1, cyrillic_words + latin_words)

    return {
        "word_count": len(words),
        "unique_ratio": unique_ratio,
        "repeat_ratio": 1.0 - unique_ratio,
        "cyrillic_ratio": cyrillic_words / total,
        "latin_ratio": latin_words / total,
    }


def calculate_quality(candidate, review_map, dominant_language="ru"):
    base_score = safe_float(candidate.get("score"))

    signals = set(candidate.get("signals", []))
    sources = set(candidate.get("sources", []))

    signal_bonus = sum(
        SIGNAL_WEIGHTS.get(signal, 0.0)
        for signal in signals
    )
    signal_bonus = min(signal_bonus, 6.0)

    transcript = review_text(candidate, review_map)
    metrics = transcript_metrics(transcript)

    word_count = metrics["word_count"]
    transcript_bonus = 0.0
    notes = []

    if word_count == 0:
        transcript_bonus -= 3.0
        notes.append("Нет распознанной речи")
    elif word_count < 4:
        transcript_bonus -= 1.5
        notes.append("Очень короткая расшифровка")
    elif 8 <= word_count <= 100:
        transcript_bonus += 2.0
        notes.append("Информативная расшифровка")
    elif word_count > 140:
        transcript_bonus -= 1.5
        notes.append("Слишком длинная расшифровка")

    if word_count >= 10 and metrics["unique_ratio"] < 0.40:
        transcript_bonus -= 2.5
        notes.append("Много повторяющихся слов")
    elif word_count >= 10 and metrics["unique_ratio"] < 0.55:
        transcript_bonus -= 1.0
        notes.append("Повышенная повторяемость текста")

    # Для русскоязычного стрима преимущественно английский текст
    # считается возможным игровым диалогом или ошибкой распознавания.
    if (
        dominant_language == "ru"
        and word_count >= 8
        and metrics["latin_ratio"] >= 0.75
    ):
        transcript_bonus -= 4.0
        notes.append("Преимущественно английская расшифровка")

    if (
        dominant_language == "ru"
        and word_count >= 8
        and metrics["latin_ratio"] >= 0.45
    ):
        transcript_bonus -= 1.5
        notes.append("Смешанная или преимущественно латинская речь")

    # Вокализация может быть хайлайтом даже без длинного текста.
    if "vocalization" in signals and word_count < 8:
        transcript_bonus += 1.0
        notes.append("Есть вокальная реакция")

    if {"audio", "text"}.issubset(sources):
        source_bonus = 1.5
    elif "text" in sources or "audio" in sources:
        source_bonus = 0.5
    else:
        source_bonus = 0.0

    duration = candidate["duration"]

    if duration > 75:
        duration_penalty = 4.0
    elif duration > 60:
        duration_penalty = 2.5
    elif duration < 10:
        duration_penalty = 1.0
    else:
        duration_penalty = 0.0

    rank_score = (
        base_score
        + signal_bonus
        + transcript_bonus
        + source_bonus
        - duration_penalty
    )

    components = {
        "base_score": round(base_score, 2),
        "signal_bonus": round(signal_bonus, 2),
        "transcript_bonus": round(transcript_bonus, 2),
        "source_bonus": round(source_bonus, 2),
        "duration_penalty": round(duration_penalty, 2),
        "transcript_metrics": {
            key: round(value, 3) if isinstance(value, float) else value
            for key, value in metrics.items()
        },
        "transcript_notes": notes,
        "signal_families": sorted(get_signal_families(signals)),
        "rank_score": round(rank_score, 2),
    }

    return rank_score, components


def overlap_ratio(a, b):
    intersection = max(
        0.0,
        min(a["end"], b["end"]) - max(a["start"], b["start"])
    )

    if intersection <= 0:
        return 0.0

    shorter = min(a["duration"], b["duration"])

    if shorter <= 0:
        return 0.0

    return intersection / shorter


def temporal_bonus(candidate, selected):
    if not selected:
        return 0.0

    center = (candidate["start"] + candidate["end"]) / 2

    distances = [
        abs(
            center - (item["start"] + item["end"]) / 2
        )
        for item in selected
    ]

    return min(6.0, min(distances) / 90.0 * 6.0)


def select_candidates(
    candidates,
    count,
    min_score,
    min_duration,
    max_duration,
    max_overlap,
    review_map,
    dominant_language,
    target_duration=0.0,
):
    eligible = []

    for candidate in candidates:
        duration = candidate["duration"]

        if duration < min_duration or duration > max_duration:
            continue

        if candidate["score"] < min_score:
            continue

        rank_score, components = calculate_quality(
            candidate,
            review_map,
            dominant_language,
        )

        candidate["auto_selection"] = {
            "components": components,
            "rank_score": round(rank_score, 2),
        }

        eligible.append(candidate)

    print(f"Кандидатов после фильтрации: {len(eligible)}")

    selected = []
    selected_families = set()
    remaining = list(eligible)
    total_duration = 0.0

    while remaining and len(selected) < count:
        if target_duration and total_duration >= target_duration:
            break

        best = None
        best_total = None

        for candidate in remaining:
            quality = candidate["auto_selection"]["rank_score"]

            diversity = temporal_bonus(candidate, selected)

            families = set(
                candidate["auto_selection"]["components"]["signal_families"]
            )

            new_families = families - selected_families
            family_bonus = min(2.5, len(new_families) * 1.25)

            total = quality + diversity + family_bonus

            candidate["auto_selection"].update({
                "temporal_diversity_bonus": round(diversity, 2),
                "signal_diversity_bonus": round(family_bonus, 2),
                "final_selection_score": round(total, 2),
            })

            if best is None or total > best_total:
                best = candidate
                best_total = total

        if best is None:
            break

        conflict = None

        for chosen in selected:
            if overlap_ratio(best, chosen) > max_overlap:
                conflict = chosen
                break

        remaining.remove(best)

        if conflict is not None:
            print(
                f"Пропущен {best['id']}: "
                f"пересекается с {conflict['id']}"
            )
            continue

        # При заданной целевой длине не даём большому клипу сильно превысить её.
        if target_duration:
            limit = target_duration * 1.08

            if (
                total_duration + best["duration"] > limit
                and total_duration > target_duration * 0.8
            ):
                print(
                    f"Пропущен {best['id']}: "
                    f"превысит целевую длину ({best['duration']:.1f} сек.)"
                )
                continue

        families = set(
            best["auto_selection"]["components"]["signal_families"]
        )
        selected_families.update(families)

        reasons = [
            f"Исходная оценка: {best['score']:.1f}",
        ]

        if best.get("signals"):
            reasons.append("Сигналы: " + ", ".join(best["signals"]))

        if best.get("sources"):
            reasons.append("Источники: " + ", ".join(best["sources"]))

        reasons.extend(
            best["auto_selection"]["components"]["transcript_notes"]
        )

        if best.get("merged_ids"):
            reasons.append(
                "Объединены кандидаты: " + ", ".join(best["merged_ids"])
            )

        best["auto_selection"]["selection_reason"] = reasons
        selected.append(best)
        total_duration += best["duration"]

        print(
            f"Выбран {best['id']}: "
            f"{best['start']:.2f}–{best['end']:.2f} | "
            f"score={best['score']:.1f} | итог={best_total:.1f}"
        )

    return sorted(selected, key=lambda item: item["start"])


def main():
    parser = argparse.ArgumentParser(
        description="Автоматический отбор хайлайтов v3"
    )

    parser.add_argument("--input", default=str(DEFAULT_INPUT))
    parser.add_argument(
        "--review",
        default="",
        help="Необязательный json с ручной проверкой кандидатов (verdict, review_context)",
    )
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))

    parser.add_argument("--count", type=int, default=7)
    parser.add_argument("--min-score", type=float, default=15)
    parser.add_argument("--min-duration", type=float, default=6)
    parser.add_argument("--max-duration", type=float, default=90)
    parser.add_argument("--max-overlap", type=float, default=0.45)
    parser.add_argument("--merge-gap", type=float, default=1.5)

    parser.add_argument(
        "--target-duration",
        type=float,
        default=0.0,
        help="Целевая суммарная длина выбора в секундах (0 = без цели, только --count)",
    )

    parser.add_argument(
        "--boundary-overlap",
        type=float,
        default=2.0,
        help="Максимальное пересечение для автоматического объединения",
    )

    parser.add_argument(
        "--dominant-language",
        choices=["ru", "en", "none"],
        default="ru",
        help="Основной язык речи стримера",
    )

    args = parser.parse_args()

    input_path = Path(args.input)
    output_path = Path(args.output)

    print("=" * 60)
    print("АВТОМАТИЧЕСКИЙ ОТБОР ХАЙЛАЙТОВ V3")
    print("=" * 60)

    data = load_json(input_path)
    raw_candidates = get_candidates(data)
    review_map = load_review_map(Path(args.review)) if args.review else {}

    print(f"Исходных кандидатов: {len(raw_candidates)}")
    print(f"Записей LLM review: {len(review_map)}")

    candidates = []

    for index, raw in enumerate(raw_candidates, 1):
        item = normalize_candidate(raw, index)

        if item is not None:
            item["review_context"] = review_text(item, review_map)
            candidates.append(item)

    print(f"Корректных кандидатов: {len(candidates)}")

    merged = merge_nearby_candidates(
        candidates,
        merge_gap=args.merge_gap,
        max_duration=args.max_duration,
        boundary_overlap=args.boundary_overlap,
    )

    print(f"После объединения: {len(merged)}")

    selected = select_candidates(
        candidates=merged,
        count=args.count,
        min_score=args.min_score,
        min_duration=args.min_duration,
        max_duration=args.max_duration,
        max_overlap=args.max_overlap,
        review_map=review_map,
        dominant_language=args.dominant_language,
        target_duration=args.target_duration,
    )

    result = {}

    if isinstance(data, dict):
        result.update(data)

    result.update({
        "version": 3,
        "total_candidates": len(candidates),
        "total_groups": len(merged),
        "total_selected": len(selected),
        "candidates": selected,
        "auto_selection": {
            "version": 3,
            "method": "local_heuristic",
            "requested_count": args.count,
            "min_score": args.min_score,
            "min_duration": args.min_duration,
            "max_duration": args.max_duration,
            "max_overlap": args.max_overlap,
            "merge_gap": args.merge_gap,
            "boundary_overlap": args.boundary_overlap,
            "dominant_language": args.dominant_language,
            "review_file_used": str(review_path) if review_map else None,
            "selection_note": (
                "Локальная эвристическая оценка. "
                "Учитываются исходный score, сигналы, "
                "информативность и язык транскрипта. "
                "Источник каждой реплики и содержание видео "
                "автоматически не подтверждаются."
            ),
        },
    })

    output_path.parent.mkdir(parents=True, exist_ok=True)

    output_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print()
    print("=" * 60)
    print("ОТБОР ЗАВЕРШЁН")
    print("=" * 60)
    print(f"Объединённых групп: {len(merged)}")
    print(f"Выбрано клипов: {len(selected)}")
    print(
        "Суммарная длина: "
        f"{sum(item['duration'] for item in selected) / 60:.1f} мин."
    )
    print(f"Результат: {output_path}")

    if not args.target_duration and len(selected) < args.count:
        print(
            "ВНИМАНИЕ: подходящих кандидатов меньше "
            "запрошенного количества."
        )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ОШИБКА: {exc}", file=sys.stderr)
        raise
