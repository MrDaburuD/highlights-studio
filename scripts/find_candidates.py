#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Поиск кандидатов на смешные хайлайты.

Источники:
- WhisperX JSON: речевые маркеры, крики, смех, необычные реплики.
- audio_features.json: сильные пики громкости.

Все итоговые start/end записываются в шкале камеры.
Формула: camera_time = audio_time - audio_shift.
"""

import argparse
import json
import re
import subprocess
from pathlib import Path


# ---------------------------------------------------------
# Настройки поиска
# ---------------------------------------------------------

TEXT_MARKERS = {
    "laughter": {
        "score": 18,
        "patterns": [
            r"\bахах+\b",
            r"\bхаха+\b",
            r"\bха-ха+\b",
            r"\bсмешно\b",
            r"\bржу\b",
            r"\bне могу\b",
            r"\bлол\b",
            r"\blol\b",
            r"\blmao\b",
            r"\blolol\b",
        ],
    },
    "self_irony": {
        "score": 20,
        "patterns": [
            r"\bя идиот\b",
            r"\bя дурак\b",
            r"\bну я и\b",
            r"\bгениально сыграл\b",
            r"\bмолодец\b",
            r"\bвот это я\b",
            r"\bсам виноват\b",
            r"\bмой косяк\b",
            r"\bi am an idiot\b",
            r"\bi'm an idiot\b",
            r"\bwell played\b",
        ],
    },
    "surprise": {
        "score": 12,
        "patterns": [
            r"\bты видел\b",
            r"\bчто произошло\b",
            r"\bкак это\b",
            r"\bне может быть\b",
            r"\bчто за\b",
            r"\bоткуда\b",
            r"\bсерьёзно\b",
            r"\bсерьезно\b",
            r"\bты это видел\b",
            r"\bwhat happened\b",
            r"\bno way\b",
            r"\bare you serious\b",
            r"\bwhat the hell\b",
        ],
    },
    "absurdity": {
        "score": 12,
        "patterns": [
            r"\bкакого\b",
            r"\bчто происходит\b",
            r"\bя не понимаю\b",
            r"\bэто вообще\b",
            r"\bчто за бред\b",
            r"\bчто за фигня\b",
            r"\bэто нормально\b",
            r"\bчто мы делаем\b",
            r"\bwhat the fuck\b",
            r"\bwhat the hell\b",
            r"\bwhat is happening\b",
            r"\bwhat are we doing\b",
        ],
    },
    "profanity": {
        "score": 7,
        "patterns": [
            r"\bбля\b",
            r"\bблин\b",
            r"\bсука\b",
            r"\bпиздец\b",
            r"\bнахуй\b",
            r"\bебать\b",
            r"\bfuck\b",
            r"\bfucked\b",
            r"\bshit\b",
            r"\bdamn\b",
        ],
    },
    "reaction": {
        "score": 10,
        "patterns": [
            r"\bааа+\b",
            r"\bооо+\b",
            r"\bэээ+\b",
            r"\bты чего\b",
            r"\bподожди\b",
            r"\bпогоди\b",
            r"\bне-не-не\b",
            r"\bчто это было\b",
            r"\bя в шоке\b",
            r"\boh my god\b",
            r"\bholy shit\b",
            r"\bwait wait\b",
        ],
    },
}


# ---------------------------------------------------------
# Работа с файлами
# ---------------------------------------------------------

def read_json(path):
    path = Path(path)

    if not path.exists():
        raise FileNotFoundError(f"Файл не найден: {path}")

    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_camera_duration(path):
    """Получает длительность камеры через ffprobe."""

    result = subprocess.run(
        [
            "ffprobe",
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )

    return float(result.stdout.strip())


# ---------------------------------------------------------
# Анализ текста
# ---------------------------------------------------------

def analyze_text(segment):
    text = segment.get("text", "").strip()
    normalized = text.lower()

    if not normalized:
        return None

    categories = []
    reasons = []
    score = 0

    for category, config in TEXT_MARKERS.items():
        matched = any(
            re.search(pattern, normalized, flags=re.IGNORECASE)
            for pattern in config["patterns"]
        )

        if matched:
            categories.append(category)
            reasons.append(f"Текстовый маркер: {category}")
            score += config["score"]

    # Длинные эмоциональные вокализации:
    # ОООООО, ААААА, ЭЭЭЭЭ и похожие фрагменты.
    vocalization = re.search(
        r"(?:[аоэуиы]{5,}|[aeiou]{5,})",
        normalized,
        flags=re.IGNORECASE,
    )

    if vocalization and float(segment.get("end", 0)) - float(
        segment.get("start", 0)
    ) >= 1.0:
        categories.append("vocalization")
        reasons.append("Продолжительная вокализация")
        score += 25

    # Повторение одного слова может указывать на эмоциональную реакцию.
    repeated_words = re.search(
        r"\b(\w+)(?:[\s,]+\1){2,}\b",
        normalized,
        flags=re.IGNORECASE,
    )

    if repeated_words:
        categories.append("repetition")
        reasons.append("Повторение слова")
        score += 7

    if score <= 0:
        return None

    return {
        "start": float(segment["start"]),
        "end": float(segment["end"]),
        "source": "text",
        "score": min(score, 45),
        "categories": sorted(set(categories)),
        "reasons": reasons,
        "text": text,
    }


# ---------------------------------------------------------
# Анализ аудиособытий
# ---------------------------------------------------------

def analyze_audio_events(audio_data, min_spike_db):
    signals = []

    for event in audio_data.get("events", []):
        if event.get("type") != "volume_spike":
            continue

        intensity = float(event.get("max_relative_db", 0))

        if intensity < min_spike_db:
            continue

        score = min(20, max(0, (intensity - 12) * 1.2))

        signals.append({
            "start": float(event["start"]),
            "end": float(event["end"]),
            "source": "audio",
            "score": round(score, 1),
            "categories": ["volume_spike"],
            "reasons": [
                f"Пик громкости: +{intensity:.1f} dB"
            ],
            "text": "",
        })

    return signals


# ---------------------------------------------------------


# ---------------------------------------------------------
# Объединение сигналов в эпизоды
# ---------------------------------------------------------

def merge_signals(signals, merge_gap, max_episode_span=20.0):
    """
    Объединяет близкие сигналы.
    Не позволяет цепочке событий растягивать один эпизод
    на несколько минут.
    """

    if not signals:
        return []

    signals = sorted(signals, key=lambda x: x["start"])

    groups = []
    current = [signals[0]]
    current_start = signals[0]["start"]
    current_end = signals[0]["end"]

    for signal in signals[1:]:
        close_enough = signal["start"] <= current_end + merge_gap
        within_max_span = (
            max(current_end, signal["end"]) - current_start
            <= max_episode_span
        )

        if close_enough and within_max_span:
            current.append(signal)
            current_end = max(current_end, signal["end"])
        else:
            groups.append(current)
            current = [signal]
            current_start = signal["start"]
            current_end = signal["end"]

    groups.append(current)

    return groups


def build_candidate(group, index, args, camera_duration, segments):
    core_start = min(s["start"] for s in group)
    core_end = max(s["end"] for s in group)

    text_signals = [
        s for s in group if s["source"] == "text"
    ]

    audio_signals = [
        s for s in group if s["source"] == "audio"
    ]

    # Самый сильный сигнал учитывается полностью.
    # Дополнительные сигналы дают меньшую прибавку.
    text_scores = sorted(
        [s["score"] for s in text_signals],
        reverse=True,
    )

    audio_scores = sorted(
        [s["score"] for s in audio_signals],
        reverse=True,
    )

    text_score = 0
    if text_scores:
        text_score = min(
            45,
            text_scores[0]
            + sum(text_scores[1:]) * 0.25,
        )

    audio_score = 0
    if audio_scores:
        audio_score = min(
            20,
            audio_scores[0]
            + sum(audio_scores[1:]) * 0.20,
        )

    # Подтверждение события независимыми источниками.
    diversity_bonus = (
        10 if text_signals and audio_signals else 0
    )

    total_score = min(
        100,
        round(text_score + audio_score + diversity_bonus),
    )

    audio_start = max(0, core_start - args.context_before)
    audio_end = core_end + args.context_after

    camera_start = audio_start - args.audio_shift
    camera_end = audio_end - args.audio_shift

    camera_start = max(0, camera_start)
    camera_end = min(camera_duration, camera_end)

    if camera_end <= camera_start:
        return None

    episode_text = []

    for segment in segments:
        if (
            float(segment["end"]) >= audio_start
            and float(segment["start"]) <= audio_end
        ):
            text = segment.get("text", "").strip()

            if text:
                episode_text.append(text)

    full_text = " ".join(episode_text)

    full_text = re.sub(
        r"([аоэуиыaeiou])\1{4,}",
        "[длинная вокализация]",
        full_text,
        flags=re.IGNORECASE,
    )

    # Объединяем соседние фрагменты одной продолжительной вокализации.
    full_text = re.sub(
        r"(?:\s*\[длинная вокализация\]){2,}",
        " [длинная вокализация]",
        full_text,
    )
    full_text = re.sub(r"\s+", " ", full_text).strip()

    reasons = []

    for signal in group:
        for reason in signal["reasons"]:
            if reason not in reasons:
                reasons.append(reason)

    categories = sorted({
        category
        for signal in group
        for category in signal["categories"]
    })

    sources = sorted({
        signal["source"]
        for signal in group
    })

    return {
        "id": f"candidate_{index:03d}",
        "start": round(camera_start, 2),
        "end": round(camera_end, 2),
        "duration": round(camera_end - camera_start, 2),
        "core_start_audio": round(core_start, 2),
        "core_end_audio": round(core_end, 2),
        "score": total_score,
        "category": "funny",
        "text": full_text,
        "signals": categories,
        "sources": sources,
        "reasons": reasons,
        "needs_llm_review": True,
    }



def deduplicate_candidates(candidates, overlap_threshold=0.5):
    """
    Удаляет кандидатов, сильно перекрывающихся по времени.
    Приоритет получает кандидат с большей оценкой.
    """

    ranked = sorted(
        candidates,
        key=lambda x: x["score"],
        reverse=True,
    )

    selected = []

    for candidate in ranked:
        duplicate = False

        for existing in selected:
            overlap = max(
                0,
                min(candidate["end"], existing["end"])
                - max(candidate["start"], existing["start"]),
            )

            shorter_duration = min(
                candidate["end"] - candidate["start"],
                existing["end"] - existing["start"],
            )

            if shorter_duration <= 0:
                continue

            overlap_ratio = overlap / shorter_duration

            if overlap_ratio >= overlap_threshold:
                duplicate = True
                break

        if not duplicate:
            selected.append(candidate)

    return sorted(selected, key=lambda x: x["start"])


def main():
    parser = argparse.ArgumentParser(
        description="Поиск кандидатов на смешные хайлайты"
    )

    parser.add_argument(
        "--transcript",
        required=True,
        help="Расшифровка WhisperX (json) с таймингами слов",
    )

    parser.add_argument(
        "--audio",
        required=True,
        help="Результат analyze_audio.py (json)",
    )

    parser.add_argument(
        "--camera",
        default=None,
        help="Видеофайл для определения длительности "
             "(не нужен, если задан --camera-duration)",
    )

    parser.add_argument(
        "--output",
        default="analysis/candidates.json",
    )

    parser.add_argument(
        "--audio-shift",
        type=float,
        default=0.0,
        help="Сдвиг аудио относительно видео в секундах (0, если записано синхронно)",
    )

    parser.add_argument(
        "--context-before",
        type=float,
        default=8.0,
    )

    parser.add_argument(
        "--context-after",
        type=float,
        default=10.0,
    )

    parser.add_argument(
        "--merge-gap",
        type=float,
        default=4.0,
    )

    parser.add_argument(
        "--min-spike-db",
        type=float,
        default=16.0,
    )

    parser.add_argument(
        "--min-score",
        type=int,
        default=20,
    )

    parser.add_argument(
        "--camera-duration",
        type=float,
        default=None,
        help="Необязательная длительность камеры в секундах",
    )

    args = parser.parse_args()

    print("Читаю WhisperX...")
    transcript = read_json(args.transcript)
    segments = transcript.get("segments", [])

    print("Читаю аудиоанализ...")
    audio_data = read_json(args.audio)

    if args.camera_duration is not None:
        camera_duration = args.camera_duration
    elif args.camera:
        print("Определяю длительность камеры...")
        camera_duration = get_camera_duration(args.camera)
    else:
        parser.error("нужен --camera или --camera-duration")

    print(f"Длительность камеры: {camera_duration:.2f} сек.")
    print(f"Сегментов WhisperX: {len(segments)}")

    text_signals = []

    for segment in segments:
        signal = analyze_text(segment)

        if signal:
            text_signals.append(signal)

    audio_signals = analyze_audio_events(
        audio_data,
        args.min_spike_db,
    )

    all_signals = text_signals + audio_signals

    print("\nНайдено сигналов:")
    print(f"  Текстовых: {len(text_signals)}")
    print(f"  Аудио:     {len(audio_signals)}")
    print(f"  Всего:     {len(all_signals)}")

    groups = merge_signals(
        all_signals,
        args.merge_gap,
    )

    candidates = []

    for index, group in enumerate(groups, 1):
        candidate = build_candidate(
            group,
            index,
            args,
            camera_duration,
            segments,
        )

        if candidate is None:
            continue

        if candidate["score"] < args.min_score:
            continue

        candidates.append(candidate)

    # Удаляем дублирующиеся эпизоды.
    before_dedup = len(candidates)
    candidates = deduplicate_candidates(candidates)
    removed_duplicates = before_dedup - len(candidates)

    print(f"Удалено дубликатов: {removed_duplicates}")

    # Сначала сохраняем в хронологическом порядке.
    candidates.sort(key=lambda x: x["start"])

    result = {
        "version": 1,
        "timeline_reference": "cam",
        "source_camera": args.camera,
        "audio_shift": args.audio_shift,
        "settings": {
            "context_before": args.context_before,
            "context_after": args.context_after,
            "merge_gap": args.merge_gap,
            "min_spike_db": args.min_spike_db,
            "min_score": args.min_score,
        },
        "total_signals": len(all_signals),
        "total_groups": len(groups),
        "total_candidates": len(candidates),
        "candidates": candidates,
    }

    write_json(args.output, result)

    print("\nРезультат:")
    print(f"  Групп сигналов: {len(groups)}")
    print(f"  Кандидатов:     {len(candidates)}")
    print(f"  Файл:           {args.output}")

    print("\nПервые 15 кандидатов:")

    top = sorted(
        candidates,
        key=lambda x: x["score"],
        reverse=True,
    )[:15]

    for candidate in top:
        print(
            f'\n{candidate["id"]} | '
            f'{candidate["start"]:.2f}-'
            f'{candidate["end"]:.2f} | '
            f'{candidate["duration"]:.1f} сек. | '
            f'Оценка: {candidate["score"]}'
        )

        print(
            "  Сигналы: "
            + ", ".join(candidate["signals"])
        )

        preview = candidate["text"][:250].replace("\n", " ")
        print(f"  Текст: {preview}")

    print("\nГотово.")


if __name__ == "__main__":
    main()