
#!/usr/bin/env bash
set -euo pipefail

# Нормализация громкости ролика до -16 LUFS в два прохода (измерение и коррекция).
# Видео копируется без перекодирования, звук перекодируется в AAC.
#
#   bash scripts/normalize_loudness.sh вход.mp4 выход.mp4

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ $# -lt 2 ]]; then
    echo "Использование: bash scripts/normalize_loudness.sh вход.mp4 выход.mp4"
    exit 1
fi

INPUT="$1"
OUTPUT="$2"

if command -v python >/dev/null 2>&1; then
    PY=python
elif command -v python3 >/dev/null 2>&1; then
    PY=python3
else
    echo "ОШИБКА: не найден python."
    exit 1
fi

LOG_DIR="analysis/loudness"
PASS1_LOG="$LOG_DIR/normalization_pass1.log"

mkdir -p "$LOG_DIR"

if [[ ! -f "$INPUT" ]]; then
    echo "ОШИБКА: не найден файл $INPUT"
    exit 1
fi

COMPRESSOR="acompressor=threshold=0.18:ratio=1.5:attack=20:release=250:makeup=1:knee=2.5:detection=rms"

echo "========== ПРОХОД 1: ИЗМЕРЕНИЕ =========="
echo "Вход: $INPUT"

ffmpeg -y -hide_banner -nostats \
    -i "$INPUT" \
    -map 0:a:0 \
    -af "$COMPRESSOR,loudnorm=I=-16:TP=-1.5:LRA=20:print_format=json" \
    -f null - \
    2>"$PASS1_LOG"

MEASUREMENTS="$("$PY" - "$PASS1_LOG" <<'PY'
import json
import sys
from pathlib import Path

content = Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace")
decoder = json.JSONDecoder()
measurement = None

for position, char in enumerate(content):
    if char != "{":
        continue
    try:
        candidate, _ = decoder.raw_decode(content[position:])
    except json.JSONDecodeError:
        continue

    if all(key in candidate for key in (
        "input_i",
        "input_tp",
        "input_lra",
        "input_thresh",
        "target_offset",
    )):
        measurement = candidate

if measurement is None:
    sys.exit("Не удалось извлечь измерения loudnorm.")

keys = (
    "input_i",
    "input_tp",
    "input_lra",
    "input_thresh",
    "target_offset",
)

values = [str(measurement[key]) for key in keys]

for value in values:
    try:
        number = float(value)
        if not (number == number and abs(number) != float("inf")):
            raise ValueError()
    except ValueError:
        sys.exit(f"Некорректное измерение: {value}")

print(",".join(values))
PY
)"

IFS=',' read -r INPUT_I INPUT_TP INPUT_LRA INPUT_THRESH OFFSET <<< "$MEASUREMENTS"

echo "Измерения:"
echo "Input I:       $INPUT_I"
echo "Input TP:      $INPUT_TP"
echo "Input LRA:     $INPUT_LRA"
echo "Input thresh:  $INPUT_THRESH"
echo "Target offset: $OFFSET"

echo
echo "========== ПРОХОД 2: НОРМАЛИЗАЦИЯ =========="

FILTER="${COMPRESSOR},loudnorm=I=-16:TP=-1.5:LRA=20:measured_I=${INPUT_I}:measured_TP=${INPUT_TP}:measured_LRA=${INPUT_LRA}:measured_thresh=${INPUT_THRESH}:offset=${OFFSET}:print_format=summary"

ffmpeg -y -hide_banner \
    -i "$INPUT" \
    -map 0:v:0 \
    -map 0:a:0 \
    -c:v copy \
    -af "$FILTER" \
    -c:a aac \
    -b:a 192k \
    -ar 48000 \
    "$OUTPUT"

echo
echo "========== ПРОВЕРКА =========="

if [[ ! -s "$OUTPUT" ]]; then
    echo "ОШИБКА: итоговый файл не создан."
    exit 1
fi

ffprobe -v error \
    -show_entries format=duration,size \
    -show_entries stream=codec_type,codec_name,width,height,sample_rate,channels \
    -of default=noprint_wrappers=1 \
    "$OUTPUT"

echo
echo "Готово: $OUTPUT"
