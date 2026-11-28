#!/usr/bin/env bash
set -Eeuo pipefail

# ============================================================
# КОНВЕЙЕР ХАЙЛАЙТОВ ИЗ ОТДЕЛЬНЫХ ФАЙЛОВ ИГРЫ И ВЕБКИ
# (game_3.mkv + webcam_3.mkv, без output.mp4 и без отдельных wav)
#
#   игра  : картинка + звук игры
#   вебка : картинка + микрофон (микрофон берётся из вебки)
#
# Результат:
#   - ролик ~15 мин (±2) с вебкой в углу + highlights.srt для CapCut
#   - 5-8 вертикальных TikTok (геймплей сверху, вебка снизу) + .srt для CapCut
#   - проекты для DaVinci Resolve (границы правите сами)
#
# ЗАПУСК (Git Bash, из папки проекта):
#   cd /path/to/your/project
#   mkdir -p work
#   bash scripts/run_pipeline_parts.sh 2>&1 | tee work/pipeline_parts.log
#
# Только анализ и проекты Resolve, без рендера:
#   PROJECT_ONLY=1 bash scripts/run_pipeline_parts.sh 2>&1 | tee work/pipeline_parts.log
#
# НАСТРОЙКИ (переменные окружения, все необязательные):
#   GAMEPLAY_PARTS="game_3.mkv"      файлы игры по порядку (несколько: "a.mkv|b.mkv")
#   WEBCAM_PARTS="webcam_3.mkv"      файлы вебки по порядку
#   MIC_STREAM=0                     номер аудиопотока микрофона в файле вебки
#   HIGHLIGHT_MINUTES=15  HIGHLIGHT_TOLERANCE_MIN=2
#   TIKTOK_COUNT=7  TIKTOK_MIN_COUNT=5  TIKTOK_MAX_COUNT=8  TIKTOK_MAX_SECONDS=60
#   PIP_CORNER=br|bl|tr|tl  PIP_WIDTH=420  PIP_MARGIN=40   вебка в углу ролика
#   WATERMARK_TEXT="@channel"        вотермарка в проектах Resolve (пусто: без неё)
#   GAME_FILL=blur|cover|fit         геймплей в TikTok
#   TOP_H=1264 CAM_H=656             высоты зон TikTok (чётные, сумма 1920)
#   MIC_VOLUME=1.0 GAME_VOLUME=0.7   баланс звука
#   GAME_OFFSET=0 CAM_OFFSET=0       сдвиг файлов друг относительно друга, сек.
#   ENCODER=libx264|h264_nvenc  CRF=20
#   WHISPER_MODEL=small  FORCE_TRANSCRIBE=1
#   RUN_NAME=...                     имя папок (по умолчанию имя первого файла игры)
# ============================================================

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# Личные настройки (не попадают в git): WATERMARK_TEXT, WHISPERX_VENV_ACTIVATE и т.п.
# Пример: WATERMARK_TEXT="@mychannel"
# shellcheck disable=SC1091
if [[ -f "$ROOT/config.local.env" ]]; then
    source "$ROOT/config.local.env"
fi

# Вывод Python в UTF-8 (иначе на Windows ломается tee).
export PYTHONIOENCODING=utf-8
export PYTHONUTF8=1

# -------------------- ИСХОДНИКИ -----------------------------

GAMEPLAY_PARTS="${GAMEPLAY_PARTS:-game_3.mkv}"
WEBCAM_PARTS="${WEBCAM_PARTS:-webcam_3.mkv}"
MIC_STREAM="${MIC_STREAM:-0}"
GAME_OFFSET="${GAME_OFFSET:-0}"
CAM_OFFSET="${CAM_OFFSET:-0}"
MIC_VOLUME="${MIC_VOLUME:-1.0}"
GAME_VOLUME="${GAME_VOLUME:-0.7}"

# Список файлов: через "|" (так безопасно для имён с пробелами),
# либо один файл, либо через пробел.
split_list() {
    local value="$1"
    local -n out_array="$2"

    if [[ "$value" == *"|"* ]]; then
        IFS='|' read -r -a out_array <<< "$value"
    elif [[ -f "$value" ]]; then
        out_array=("$value")
    else
        read -r -a out_array <<< "$value"
    fi
}

split_list "$GAMEPLAY_PARTS" GAME_PARTS_ARR
split_list "$WEBCAM_PARTS" CAM_PARTS_ARR

# -------------------- ЦЕЛИ ----------------------------------

HIGHLIGHT_MINUTES="${HIGHLIGHT_MINUTES:-15}"
HIGHLIGHT_TOLERANCE_MIN="${HIGHLIGHT_TOLERANCE_MIN:-2}"
TIKTOK_COUNT="${TIKTOK_COUNT:-7}"
TIKTOK_MIN_COUNT="${TIKTOK_MIN_COUNT:-5}"
TIKTOK_MAX_COUNT="${TIKTOK_MAX_COUNT:-8}"
TIKTOK_MAX_SECONDS="${TIKTOK_MAX_SECONDS:-60}"

# Пороги оценки: если материала не хватает на нужную длину, берётся следующий.
SCORE_LADDER="${SCORE_LADDER:-10 5 0}"

EXPAND_BEFORE="${EXPAND_BEFORE:-0}"
EXPAND_AFTER="${EXPAND_AFTER:-0}"

# -------------------- ВИДЕО ---------------------------------

ENCODER="${ENCODER:-libx264}"
CRF="${CRF:-20}"
MAX_HEIGHT="${MAX_HEIGHT:-1080}"

PIP_CORNER="${PIP_CORNER:-br}"
PIP_WIDTH="${PIP_WIDTH:-420}"
PIP_MARGIN="${PIP_MARGIN:-40}"

GAME_FILL="${GAME_FILL:-blur}"
TOP_H="${TOP_H:-}"
CAM_H="${CAM_H:-}"

PROJECT_ONLY="${PROJECT_ONLY:-0}"

# Вотермарка для проектов Resolve (пусто: без вотермарки).
WATERMARK_TEXT="${WATERMARK_TEXT:-}"

# -------------------- WHISPERX ------------------------------

WHISPER_MODEL="${WHISPER_MODEL:-small}"
WHISPER_LANGUAGE="${WHISPER_LANGUAGE:-ru}"
WHISPER_DEVICE="${WHISPER_DEVICE:-cuda}"
WHISPER_COMPUTE_TYPE="${WHISPER_COMPUTE_TYPE:-float16}"
WHISPER_BATCH_SIZE="${WHISPER_BATCH_SIZE:-2}"
FORCE_TRANSCRIBE="${FORCE_TRANSCRIBE:-0}"

# Окружение с WhisperX: путь к activate. Если не задан, ищется .venv / venv в папке проекта.
WHISPERX_VENV_ACTIVATE="${WHISPERX_VENV_ACTIVATE:-}"

if [[ -z "$WHISPERX_VENV_ACTIVATE" ]]; then
    for candidate in ".venv/Scripts/activate" ".venv/bin/activate" \
                     "venv/Scripts/activate" "venv/bin/activate"; do
        if [[ -f "$ROOT/$candidate" ]]; then
            WHISPERX_VENV_ACTIVATE="$ROOT/$candidate"
            break
        fi
    done
fi

# -------------------- ПАПКИ И ФАЙЛЫ -------------------------

FIRST_GAME="${GAME_PARTS_ARR[0]:-game}"
RUN_NAME="${RUN_NAME:-$(basename "${FIRST_GAME%.*}")}"

A_DIR="analysis/$RUN_NAME"
W_DIR="work/$RUN_NAME"
O_DIR="out/$RUN_NAME"

MIC_WAV="$A_DIR/mic_from_webcam.wav"
MIC_WAV_META="$A_DIR/mic_from_webcam.meta"

TRANSCRIPT_DIR="$A_DIR/whisperx_mic"
TRANSCRIPT_JSON="$TRANSCRIPT_DIR/mic_from_webcam.json"
TRANSCRIPT_META="$TRANSCRIPT_DIR/mic_from_webcam.meta"

AUDIO_FEATURES="$A_DIR/audio_features_mic.json"
CANDIDATES_JSON="$A_DIR/candidates.json"
SELECTED_JSON="$A_DIR/selected_candidates.json"
EXPANDED_JSON="$A_DIR/expanded_candidates.json"
TIKTOK_JSON="$A_DIR/tiktok_candidates.json"

H_CLIPS_DIR="$W_DIR/clips_horizontal"
RAW_CUT="$W_DIR/highlights_raw.mp4"
FINAL_CUT="$O_DIR/highlights.mp4"
HIGHLIGHTS_SRT="$O_DIR/highlights.srt"
TIMECODES="$O_DIR/highlights_timecodes.txt"
TIKTOK_DIR="$O_DIR/tiktok"
RESOLVE_DIR="$O_DIR/resolve"

TOTAL_STAGES=10
CURRENT_STAGE="Инициализация"

mkdir -p "$A_DIR" "$W_DIR" "$O_DIR" work

# -------------------- СЛУЖЕБНЫЕ ФУНКЦИИ --------------------

notify() {
    echo
    echo "============================================================"
    echo "[$(date '+%H:%M:%S')] $1"
    echo "============================================================"
    echo
}

stage_start() { CURRENT_STAGE="$1"; notify "НАЧАЛО: $1"; }
stage_done()  { notify "ЗАВЕРШЕНО: $CURRENT_STAGE"; }

fail() {
    echo "ОШИБКА: $1" >&2
    exit 1
}

on_error() {
    local exit_code=$?
    trap - ERR
    echo
    echo "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
    echo "КОНВЕЙЕР ОСТАНОВЛЕН"
    echo "Этап:   $CURRENT_STAGE"
    echo "Строка: ${BASH_LINENO[0]:-?}"
    echo "Команда: ${BASH_COMMAND:-?}"
    echo "Код ошибки: $exit_code"
    echo "Журнал: work/pipeline_parts.log"
    echo "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
    exit "$exit_code"
}

trap on_error ERR

require_file() { [[ -f "$1" ]] || fail "Не найден файл: $1"; }

require_command() {
    command -v "$1" >/dev/null 2>&1 || fail "Не найдена команда: $1"
}

pick_python() {
    if command -v python >/dev/null 2>&1; then
        PY=python
    elif command -v python3 >/dev/null 2>&1; then
        PY=python3
    else
        fail "Не найден python."
    fi
}

json_summary() {
    # json_summary файл -> "<число клипов> <суммарные секунды>"
    "$PY" - "$1" <<'PY'
import json, sys

with open(sys.argv[1], "r", encoding="utf-8-sig") as f:
    items = json.load(f).get("candidates") or []

print(len(items), round(sum(float(i["end"]) - float(i["start"]) for i in items), 1))
PY
}

signature_of() {
    # размер:дата для каждого файла
    local sig=""
    for file in "$@"; do
        sig+="$(stat -c '%s:%Y' "$file")|"
    done
    printf '%s' "$sig"
}

# ============================================================
# ЭТАП 1. ПРОВЕРКА ФАЙЛОВ
# ============================================================

stage_start "ЭТАП 1/$TOTAL_STAGES — ПРОВЕРКА ИСХОДНИКОВ"

pick_python
require_command ffmpeg
require_command ffprobe

[[ ${#GAME_PARTS_ARR[@]} -gt 0 ]] || fail "Не заданы файлы игры (GAMEPLAY_PARTS)."
[[ ${#CAM_PARTS_ARR[@]} -gt 0 ]]  || fail "Не заданы файлы вебки (WEBCAM_PARTS)."

for part_file in "${GAME_PARTS_ARR[@]}" "${CAM_PARTS_ARR[@]}"; do
    require_file "$part_file"
done

for script in analyze_audio.py find_candidates.py select_auto_candidates.py \
              expand_selected_candidates.py pick_tiktoks.py render_clips.py \
              probe_parts.py make_resolve_project.py source_map.py subtitles.py \
              normalize_loudness.sh; do
    require_file "scripts/$script"
done

TARGET_SECONDS="$("$PY" -c "print(int(float('$HIGHLIGHT_MINUTES') * 60))")"
MIN_TOTAL_SECONDS="$("$PY" -c "print(int((float('$HIGHLIGHT_MINUTES') - float('$HIGHLIGHT_TOLERANCE_MIN')) * 60))")"
MAX_TOTAL_SECONDS="$("$PY" -c "print(int((float('$HIGHLIGHT_MINUTES') + float('$HIGHLIGHT_TOLERANCE_MIN')) * 60))")"

echo "Игра:      $GAMEPLAY_PARTS"
echo "Вебка:     $WEBCAM_PARTS (микрофон: аудиопоток $MIC_STREAM)"
echo "Цель:      ролик ${HIGHLIGHT_MINUTES} ± ${HIGHLIGHT_TOLERANCE_MIN} мин., TikTok: ${TIKTOK_MIN_COUNT}-${TIKTOK_MAX_COUNT}"
echo "Результат: $O_DIR/"
echo

"$PY" scripts/probe_parts.py \
    --game-parts "${GAME_PARTS_ARR[@]}" \
    --cam-parts "${CAM_PARTS_ARR[@]}" \
    --mic-stream "$MIC_STREAM"

STREAM_SECONDS="$("$PY" scripts/probe_parts.py \
    --game-parts "${GAME_PARTS_ARR[@]}" \
    --cam-parts "${CAM_PARTS_ARR[@]}" \
    --total-only)"

stage_done

# ============================================================
# ЭТАП 2. МИКРОФОН ИЗ ФАЙЛОВ ВЕБКИ В WAV
# ============================================================

stage_start "ЭТАП 2/$TOTAL_STAGES — ИЗВЛЕЧЕНИЕ МИКРОФОНА"

MIC_WAV_SIG="$(signature_of "${CAM_PARTS_ARR[@]}")stream${MIC_STREAM}"

if [[ -f "$MIC_WAV" && -f "$MIC_WAV_META" \
      && "$(cat "$MIC_WAV_META")" == "$MIC_WAV_SIG" ]]; then
    echo "Микрофон уже извлечён, пропускаю."
else
    rm -f "$MIC_WAV" "$MIC_WAV_META"

    if [[ ${#CAM_PARTS_ARR[@]} -eq 1 ]]; then
        ffmpeg -hide_banner -y -i "${CAM_PARTS_ARR[0]}" \
            -map "0:a:$MIC_STREAM" -vn -ac 1 -ar 16000 -c:a pcm_s16le "$MIC_WAV"
    else
        CONCAT_LIST="$ROOT/_mic_concat.txt"
        : > "$CONCAT_LIST"

        for part_file in "${CAM_PARTS_ARR[@]}"; do
            printf "file '%s'\n" "$part_file" >> "$CONCAT_LIST"
        done

        ffmpeg -hide_banner -y -f concat -safe 0 -i "$CONCAT_LIST" \
            -map "0:a:$MIC_STREAM" -vn -ac 1 -ar 16000 -c:a pcm_s16le "$MIC_WAV"

        rm -f "$CONCAT_LIST"
    fi

    printf '%s' "$MIC_WAV_SIG" > "$MIC_WAV_META"
fi

require_file "$MIC_WAV"

stage_done

# ============================================================
# ЭТАП 3. WHISPERX ПО МИКРОФОНУ (с кэшем)
# ============================================================

stage_start "ЭТАП 3/$TOTAL_STAGES — РАСШИФРОВКА МИКРОФОНА"

if [[ -n "$WHISPERX_VENV_ACTIVATE" && -f "$WHISPERX_VENV_ACTIVATE" ]]; then
    # shellcheck disable=SC1090
    source "$WHISPERX_VENV_ACTIVATE"
    pick_python
else
    echo "ВНИМАНИЕ: окружение WhisperX не найдено, используется системный python."
fi

TRANSCRIPT_SIGNATURE="$(signature_of "$MIC_WAV"):${WHISPER_MODEL}:${WHISPER_LANGUAGE}"

if [[ "$FORCE_TRANSCRIBE" != "1" \
      && -f "$TRANSCRIPT_JSON" \
      && -f "$TRANSCRIPT_META" \
      && "$(cat "$TRANSCRIPT_META")" == "$TRANSCRIPT_SIGNATURE" ]]; then
    echo "Расшифровка уже есть, пропускаю (FORCE_TRANSCRIBE=1 пересчитает)."
else
    require_command whisperx

    mkdir -p "$TRANSCRIPT_DIR"
    rm -f "$TRANSCRIPT_JSON" "$TRANSCRIPT_META"

    whisperx "$MIC_WAV" \
        --model "$WHISPER_MODEL" \
        --language "$WHISPER_LANGUAGE" \
        --device "$WHISPER_DEVICE" \
        --compute_type "$WHISPER_COMPUTE_TYPE" \
        --batch_size "$WHISPER_BATCH_SIZE" \
        --output_dir "$TRANSCRIPT_DIR" \
        --output_format json \
        --highlight_words True

    require_file "$TRANSCRIPT_JSON"
    printf '%s' "$TRANSCRIPT_SIGNATURE" > "$TRANSCRIPT_META"
fi

require_file "$TRANSCRIPT_JSON"

# Проверка: есть ли в дорожке речь (вдруг в вебке не микрофон).
"$PY" - "$TRANSCRIPT_JSON" "$STREAM_SECONDS" <<'PY'
import json
import sys

with open(sys.argv[1], "r", encoding="utf-8") as f:
    data = json.load(f)

words = sum(len(s.get("words", [])) for s in data.get("segments", []))
minutes = float(sys.argv[2]) / 60 or 1
per_minute = words / minutes

print(f"Распознано слов: {words} ({per_minute:.1f} в минуту)")

if per_minute < 8:
    print("ВНИМАНИЕ: речи почти нет. Возможно, в файле вебки не микрофон, "
          "а другой звук. Номер аудиопотока задаётся через MIC_STREAM=N.")
PY

stage_done

# ============================================================
# ЭТАП 4. ГРОМКОСТЬ МИКРОФОНА
# ============================================================

stage_start "ЭТАП 4/$TOTAL_STAGES — АНАЛИЗ МИКРОФОНА"

"$PY" scripts/analyze_audio.py \
    --input "$MIC_WAV" \
    --output "$AUDIO_FEATURES"

require_file "$AUDIO_FEATURES"

stage_done

# ============================================================
# ЭТАП 5. КАНДИДАТЫ, ОТБОР ПОД ДЛИНУ, ГРАНИЦЫ
# ============================================================

stage_start "ЭТАП 5/$TOTAL_STAGES — ПОИСК И ОТБОР ХАЙЛАЙТОВ"

CLIP_COUNT=0
CLIP_SECONDS=0

for SCORE in $SCORE_LADDER; do
    echo
    echo "---- порог оценки: $SCORE ----"

    "$PY" scripts/find_candidates.py \
        --transcript "$TRANSCRIPT_JSON" \
        --audio "$AUDIO_FEATURES" \
        --camera "${GAME_PARTS_ARR[0]}" \
        --camera-duration "$STREAM_SECONDS" \
        --output "$CANDIDATES_JSON" \
        --audio-shift 0 \
        --min-score "$SCORE"

    require_file "$CANDIDATES_JSON"

    "$PY" scripts/select_auto_candidates.py \
        --input "$CANDIDATES_JSON" \
        --output "$SELECTED_JSON" \
        --count 500 \
        --target-duration "$TARGET_SECONDS" \
        --min-score "$SCORE" \
        --min-duration 6 \
        --max-duration 90 \
        --max-overlap 0.45 \
        --dominant-language none

    require_file "$SELECTED_JSON"

    "$PY" scripts/expand_selected_candidates.py \
        --input "$SELECTED_JSON" \
        --output "$EXPANDED_JSON" \
        --before "$EXPAND_BEFORE" \
        --after "$EXPAND_AFTER"

    require_file "$EXPANDED_JSON"

    read -r CLIP_COUNT CLIP_SECONDS <<< "$(json_summary "$EXPANDED_JSON")"

    echo
    echo "Клипов: $CLIP_COUNT, суммарно $CLIP_SECONDS сек. (нужно $MIN_TOTAL_SECONDS-$MAX_TOTAL_SECONDS)"

    if "$PY" -c "import sys; sys.exit(0 if $CLIP_SECONDS >= $MIN_TOTAL_SECONDS else 1)"; then
        break
    fi

    echo "Материала не хватает, пробую более низкий порог."
done

if "$PY" -c "import sys; sys.exit(0 if $CLIP_SECONDS < $MIN_TOTAL_SECONDS else 1)"; then
    echo
    echo "ВНИМАНИЕ: даже при самом низком пороге набралось $CLIP_SECONDS сек. (цель $TARGET_SECONDS)."
    echo "Можно добавить контекст вокруг моментов: EXPAND_BEFORE=4 EXPAND_AFTER=4"
fi

if "$PY" -c "import sys; sys.exit(0 if $CLIP_SECONDS > $MAX_TOTAL_SECONDS else 1)"; then
    echo
    echo "ВНИМАНИЕ: набралось больше цели ($CLIP_SECONDS сек.). Ролик можно сократить в Resolve."
fi

stage_done

# ============================================================
# ЭТАП 6. ВЫБОР TIKTOK И ПРОЕКТЫ ДЛЯ DAVINCI RESOLVE
# ============================================================

stage_start "ЭТАП 6/$TOTAL_STAGES — TIKTOK И ПРОЕКТ RESOLVE"

"$PY" scripts/pick_tiktoks.py \
    --input "$EXPANDED_JSON" \
    --output "$TIKTOK_JSON" \
    --count "$TIKTOK_COUNT" \
    --min-count "$TIKTOK_MIN_COUNT" \
    --max-count "$TIKTOK_MAX_COUNT" \
    --max-duration "$TIKTOK_MAX_SECONDS"

RESOLVE_ARGS=(
    --all "$CANDIDATES_JSON"
    --selected "$EXPANDED_JSON"
    --tiktoks "$TIKTOK_JSON"
    --out-dir "$RESOLVE_DIR"
    --game-parts "${GAME_PARTS_ARR[@]}"
    --cam-parts "${CAM_PARTS_ARR[@]}"
    --game-offset "$GAME_OFFSET"
    --cam-offset "$CAM_OFFSET"
    --game-fill "$GAME_FILL"
    --pip-corner "$PIP_CORNER"
    --pip-width "$PIP_WIDTH"
    --pip-margin "$PIP_MARGIN"
    --transcript "$TRANSCRIPT_JSON"
    --watermark-text "$WATERMARK_TEXT"
)

if [[ -n "$TOP_H" ]]; then RESOLVE_ARGS+=(--top-h "$TOP_H"); fi
if [[ -n "$CAM_H" ]]; then RESOLVE_ARGS+=(--cam-h "$CAM_H"); fi

"$PY" scripts/make_resolve_project.py "${RESOLVE_ARGS[@]}"

stage_done

if [[ "$PROJECT_ONLY" == "1" ]]; then
    CURRENT_STAGE="ЗАВЕРШЕНИЕ"
    notify "ГОТОВО (PROJECT_ONLY): рендер пропущен"

    echo "ПРОЕКТЫ RESOLVE: $RESOLVE_DIR/"
    echo "ВСЕ КАНДИДАТЫ:   $RESOLVE_DIR/candidates_overview.csv"
    echo "РАСШИФРОВКА:     $TRANSCRIPT_JSON"
    exit 0
fi

# ============================================================
# ЭТАП 7. ГОРИЗОНТАЛЬНЫЕ КЛИПЫ (ИГРА + ВЕБКА В УГЛУ) И SRT
# ============================================================

stage_start "ЭТАП 7/$TOTAL_STAGES — ХАЙЛАЙТЫ: КЛИПЫ И SRT"

rm -rf "$H_CLIPS_DIR"
rm -f "$RAW_CUT"

"$PY" scripts/render_clips.py horizontal \
    --layout pip \
    --game-parts "${GAME_PARTS_ARR[@]}" \
    --cam-parts "${CAM_PARTS_ARR[@]}" \
    --game-offset "$GAME_OFFSET" \
    --cam-offset "$CAM_OFFSET" \
    --mic-volume "$MIC_VOLUME" \
    --game-volume "$GAME_VOLUME" \
    --encoder "$ENCODER" \
    --crf "$CRF" \
    --max-height "$MAX_HEIGHT" \
    --pip-corner "$PIP_CORNER" \
    --pip-width "$PIP_WIDTH" \
    --pip-margin "$PIP_MARGIN" \
    --candidates "$EXPANDED_JSON" \
    --out-dir "$H_CLIPS_DIR" \
    --cut-output "$RAW_CUT" \
    --timecodes-output "$TIMECODES" \
    --transcript "$TRANSCRIPT_JSON" \
    --srt-output "$HIGHLIGHTS_SRT"

require_file "$RAW_CUT"

stage_done

# ============================================================
# ЭТАП 8. НОРМАЛИЗАЦИЯ ЗВУКА РОЛИКА
# ============================================================

stage_start "ЭТАП 8/$TOTAL_STAGES — НОРМАЛИЗАЦИЯ ЗВУКА"

rm -f "$FINAL_CUT"

bash scripts/normalize_loudness.sh "$RAW_CUT" "$FINAL_CUT"

require_file "$FINAL_CUT"

stage_done

# ============================================================
# ЭТАП 9. TIKTOK: РЕНДЕР И SRT
# ============================================================

stage_start "ЭТАП 9/$TOTAL_STAGES — TIKTOK: ВИДЕО И SRT"

mkdir -p "$TIKTOK_DIR"
find "$TIKTOK_DIR" -maxdepth 1 -type f \( -iname '*.mp4' -o -iname '*.srt' \) -delete

VERTICAL_ARGS=(
    --layout sources
    --game-parts "${GAME_PARTS_ARR[@]}"
    --cam-parts "${CAM_PARTS_ARR[@]}"
    --game-offset "$GAME_OFFSET"
    --cam-offset "$CAM_OFFSET"
    --game-fill "$GAME_FILL"
    --mic-volume "$MIC_VOLUME"
    --game-volume "$GAME_VOLUME"
    --encoder "$ENCODER"
    --crf "$CRF"
    --candidates "$TIKTOK_JSON"
    --out-dir "$TIKTOK_DIR"
    --srt-dir "$TIKTOK_DIR"
    --transcript "$TRANSCRIPT_JSON"
)

if [[ -n "$TOP_H" ]]; then VERTICAL_ARGS+=(--top-h "$TOP_H"); fi
if [[ -n "$CAM_H" ]]; then VERTICAL_ARGS+=(--cam-h "$CAM_H"); fi

"$PY" scripts/render_clips.py vertical "${VERTICAL_ARGS[@]}"

stage_done

# ============================================================
# ЭТАП 10. ФИНАЛЬНАЯ ПРОВЕРКА
# ============================================================

stage_start "ЭТАП 10/$TOTAL_STAGES — ФИНАЛЬНАЯ ПРОВЕРКА"

"$PY" - "$FINAL_CUT" "$HIGHLIGHTS_SRT" "$TIKTOK_DIR" \
    "$MIN_TOTAL_SECONDS" "$MAX_TOTAL_SECONDS" "$TIKTOK_MIN_COUNT" "$TIKTOK_MAX_COUNT" <<'PY'
import json
import subprocess
import sys
from pathlib import Path

final_cut = Path(sys.argv[1])
highlights_srt = Path(sys.argv[2])
tiktok_dir = Path(sys.argv[3])
min_total = float(sys.argv[4])
max_total = float(sys.argv[5])
min_count = int(sys.argv[6])
max_count = int(sys.argv[7])


def probe(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error",
         "-show_entries",
         "format=duration:stream=codec_type,codec_name,width,height,sample_rate,channels",
         "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )

    if result.returncode != 0:
        sys.exit(f"Ошибка ffprobe: {path}")

    return json.loads(result.stdout)


def decodes(path):
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-v", "error", "-i", str(path), "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return result.returncode == 0 and not result.stderr.strip()


problems = []

info = probe(final_cut)
duration = float(info["format"]["duration"])

print(f"Ролик: {final_cut}")
print(f"  длительность: {int(duration // 60)}:{int(duration % 60):02d} ({duration / 60:.1f} мин.)")

if not decodes(final_cut):
    problems.append("ролик не декодируется без ошибок")

if not min_total <= duration <= max_total:
    print(f"  ВНИМАНИЕ: вне диапазона {min_total / 60:.0f}-{max_total / 60:.0f} мин.")

if highlights_srt.is_file() and highlights_srt.stat().st_size > 0:
    print(f"  SRT: {highlights_srt.name} ({highlights_srt.stat().st_size} байт)")
else:
    problems.append("нет highlights.srt")

videos = sorted(tiktok_dir.glob("*.mp4"))

print(f"\nTikTok: {len(videos)} шт.")

if not min_count <= len(videos) <= max_count:
    print(f"  ВНИМАНИЕ: количество вне диапазона {min_count}-{max_count}.")

for video in videos:
    streams = probe(video)["streams"]
    v = next((s for s in streams if s["codec_type"] == "video"), None)
    a = next((s for s in streams if s["codec_type"] == "audio"), None)

    errors = []

    if not v or not a:
        errors.append("нет видео или аудио")
    else:
        if v.get("codec_name") != "h264":
            errors.append("не H.264")
        if (v.get("width"), v.get("height")) != (1080, 1920):
            errors.append("не 1080x1920")
        if a.get("codec_name") != "aac":
            errors.append("не AAC")
        if a.get("sample_rate") != "48000":
            errors.append("не 48 кГц")
        if a.get("channels") != 2:
            errors.append("не стерео")

    if not video.with_suffix(".srt").is_file():
        errors.append("нет SRT")

    if not errors and not decodes(video):
        errors.append("ошибка декодирования")

    print(f"  {video.name}: {'OK' if not errors else 'ОШИБКА: ' + ', '.join(errors)}")

    if errors:
        problems.append(video.name)

if problems:
    sys.exit(f"Проблемы: {', '.join(problems)}")
PY

stage_done

# ============================================================
# ЗАВЕРШЕНИЕ
# ============================================================

CURRENT_STAGE="ЗАВЕРШЕНИЕ"

notify "КОНВЕЙЕР УСПЕШНО ЗАВЕРШЁН"

echo "ХАЙЛАЙТЫ:        $FINAL_CUT"
echo "SRT ХАЙЛАЙТОВ:   $HIGHLIGHTS_SRT"
echo "ТАЙМКОДЫ:        $TIMECODES"
echo "TIKTOK + SRT:    $TIKTOK_DIR/"
echo "ПРОЕКТЫ RESOLVE: $RESOLVE_DIR/"
echo "РАСШИФРОВКА:     $TRANSCRIPT_JSON"
echo "============================================================"
