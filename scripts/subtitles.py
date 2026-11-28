#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Общая логика субтитров и чтения списков клипов.

Используется render_clips.py (SRT для готовых клипов) и make_resolve_project.py
(SRT под таймлайны DaVinci Resolve). Слова берутся из расшифровки WhisperX
(json с таймингами слов) и собираются в короткие строки по 5 слов: так удобнее
читать и править в CapCut.
"""

import json
import re

MAX_WORDS = 5     # слов в одной строке субтитров
MAX_PAUSE = 0.55  # пауза (сек.), после которой начинается новая строка


def load_candidates(path):
    data = json.loads(path.read_text(encoding="utf-8"))

    if isinstance(data, list):
        items = [(None, item) for item in data]

    elif isinstance(data, dict):
        items = None

        for key in ("candidates", "expanded_candidates", "items"):
            if isinstance(data.get(key), list):
                items = [(None, item) for item in data[key]]
                break

        if items is None:
            items = [
                (key, value)
                for key, value in data.items()
                if isinstance(value, dict)
                and "start" in value
                and "end" in value
            ]

    else:
        raise ValueError("Неизвестная структура candidates.json")

    result = []

    for key, candidate in items:
        if not isinstance(candidate, dict):
            continue

        if "start" not in candidate or "end" not in candidate:
            continue

        raw_id = (
            candidate.get("id")
            or candidate.get("candidate_id")
            or candidate.get("name")
            or key
        )

        if raw_id is None:
            raise ValueError(
                f"У кандидата нет ID: {candidate}"
            )

        raw_id = str(raw_id)

        if raw_id.startswith("candidate_"):
            candidate_id = raw_id
        elif raw_id.isdigit():
            candidate_id = f"candidate_{int(raw_id):03d}"
        else:
            candidate_id = f"candidate_{raw_id}"

        candidate = dict(candidate)
        candidate["_output_id"] = candidate_id

        start = float(candidate["start"])
        end = float(candidate["end"])

        if start < 0 or end <= start:
            raise ValueError(
                f"Некорректные границы {candidate_id}: "
                f"{start}–{end}"
            )

        result.append(candidate)

    result.sort(key=lambda item: float(item["start"]))

    if not result:
        raise ValueError("В JSON не найдено ни одного кандидата")

    ids = [item["_output_id"] for item in result]

    if len(ids) != len(set(ids)):
        raise ValueError("Обнаружены повторяющиеся ID кандидатов")

    return result


def timestamp(seconds):
    """Время в формате SRT: 00:01:02,345."""

    milliseconds = round(seconds * 1000)

    hours, milliseconds = divmod(milliseconds, 3600000)
    minutes, milliseconds = divmod(milliseconds, 60000)
    seconds, milliseconds = divmod(milliseconds, 1000)

    return f"{hours:02}:{minutes:02}:{seconds:02},{milliseconds:03}"


def join_words(words):
    """Склеивает слова в строку, не отделяя пробелом знаки препинания."""

    result = ""

    for word in words:
        if not result:
            result = word
        elif re.match(r"^[,.;:!?…%)\]}]", word):
            result += word
        else:
            result += " " + word

    return result.strip()


def make_groups(words):
    """Делит слова на строки: не больше MAX_WORDS, по паузам и концам предложений."""

    groups = []
    current = []

    for word in words:
        token = word.get("word", "").strip()

        if not token:
            continue

        if current:
            pause = word["start"] - current[-1]["end"]
            sentence_end = bool(re.search(r"[.!?…]$", current[-1]["word"]))

            if len(current) >= MAX_WORDS or pause > MAX_PAUSE or sentence_end:
                groups.append(current)
                current = []

        current.append(word)

    if current:
        groups.append(current)

    return groups


def words_in_window(segments, start, end, offset=0.0):
    """
    Слова из расшифровки, попавшие в окно [start, end].
    Времена пересчитываются так, что начало окна становится offset.
    """

    words = []

    for segment in segments:
        for word in segment.get("words", []):
            if word.get("start") is None or word.get("end") is None:
                continue

            w_start = float(word["start"])
            w_end = float(word["end"])

            if w_end <= start or w_start >= end:
                continue

            words.append({
                "word": word.get("word", "").strip(),
                "start": max(w_start, start) - start + offset,
                "end": min(w_end, end) - start + offset,
            })

    words.sort(key=lambda item: item["start"])

    return words


def entries_from_words(words):
    """[(начало, конец, текст)] для строк субтитров."""

    entries = []

    for group in make_groups(words):
        start = group[0]["start"]
        end = group[-1]["end"]

        if end > start:
            entries.append((start, end, join_words([w["word"] for w in group])))

    return entries


def format_srt(entries):
    """Текст файла SRT и число строк."""

    blocks = [
        f"{number}\n{timestamp(start)} --> {timestamp(end)}\n{text}\n"
        for number, (start, end, text) in enumerate(entries, start=1)
    ]

    return "\n".join(blocks), len(entries)


def make_srt(candidate, segments):
    """SRT для одного клипа; времена отсчитываются от начала клипа."""

    start = float(candidate["start"])
    end = float(candidate["end"])

    return format_srt(entries_from_words(words_in_window(segments, start, end)))


def build_srt(candidates, segments, durations=None):
    """
    Один SRT для видео, склеенного из нескольких клипов подряд.
    durations: фактические длительности клипов (по умолчанию end - start).
    """

    entries = []
    offset = 0.0

    for index, candidate in enumerate(candidates):
        start = float(candidate["start"])
        end = float(candidate["end"])

        words = words_in_window(segments, start, end, offset)
        entries.extend(entries_from_words(words))

        offset += durations[index] if durations else end - start

    return format_srt(entries)
