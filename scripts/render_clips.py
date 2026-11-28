#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Нарезка хайлайтов из ОДНОГО видео (output.mp4) без сдвига аудио.

Режимы:
  horizontal  горизонтальные клипы + склейка в один ролик
              (--layout pip: игра + вебка в углу из отдельных файлов gameplay/game_N и webcam_N)
  vertical    вертикальные клипы 1080x1920 + отдельные SRT

Звук:
  --audio-source video  берётся общий звук из самого видео (по умолчанию)
  --audio-source wavs   микс из mic_audio.wav и game_audio.wav
                        с регулировкой громкости (--mic-volume, --game-volume)

Вертикальная раскладка:
  fit    весь кадр по центру на размытом фоне (работает всегда)
  split  геймплей сверху, полоса под субтитры, вебка снизу;
         нужны --cam-box и (по желанию) --game-box в пикселях исходного кадра
         в формате ширина:высота:x:y
  sources геймплей сверху, вебка снизу, БЕЗ полосы под субтитры; картинка и звук
         берутся из отдельных файлов gameplay_N / webcam_N (--game-parts, --cam-parts)
  auto   sources, если заданы куски; иначе split, если задан --cam-box; иначе fit
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

from subtitles import build_srt, load_candidates, make_srt  # noqa: E402
from source_map import probe_media  # noqa: E402
from source_map import PartMap, split_interval  # noqa: E402


# ---------------------------------------------------------
# Общие помощники
# ---------------------------------------------------------

def run(command, label):
    try:
        subprocess.run(command, cwd=ROOT, check=True)
    except subprocess.CalledProcessError as error:
        sys.exit(f"\nОШИБКА ffmpeg ({label}), код {error.returncode}")
    except FileNotFoundError:
        sys.exit("ОШИБКА: ffmpeg не найден в PATH.")


def video_codec_args(encoder, crf):
    if encoder == "h264_nvenc":
        return [
            "-c:v", "h264_nvenc",
            "-preset", "p5",
            "-rc", "vbr",
            "-cq", str(crf + 2),
            "-b:v", "0",
            "-pix_fmt", "yuv420p",
        ]

    if encoder == "libx264":
        return [
            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", str(crf),
            "-pix_fmt", "yuv420p",
        ]

    sys.exit(f"Неизвестный кодировщик: {encoder} (libx264 или h264_nvenc)")


def input_args(args, start):
    command = ["-ss", f"{start:.3f}", "-i", str(args.video)]

    if args.audio_source == "wavs":
        command += ["-ss", f"{start:.3f}", "-i", str(args.mic)]
        command += ["-ss", f"{start:.3f}", "-i", str(args.game)]

    return command


def fades_filter(args, duration, fade_in=True, fade_out=True):
    fade = min(args.fade, duration / 4)
    parts = []

    if fade_in:
        parts.append(f"afade=t=in:st=0:d={fade:.3f}")

    if fade_out:
        parts.append(f"afade=t=out:st={max(0.0, duration - fade):.3f}:d={fade:.3f}")

    return ",".join(parts) if parts else "anull"


def audio_graph(args, duration):
    fades = fades_filter(args, duration)

    loudness = ""
    target_lufs = getattr(args, "loudnorm_i", 0.0)

    if target_lufs:
        loudness = f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11,"

    if args.audio_source == "wavs":
        # amix делит громкость на число входов, volume=2 это компенсирует.
        return (
            f"[1:a]volume={args.mic_volume}[m];"
            f"[2:a]volume={args.game_volume}[g];"
            "[m][g]amix=inputs=2:duration=longest,volume=2,"
            f"alimiter=limit=0.95,{loudness}{fades}[a]"
        )

    return f"[0:a:{args.audio_stream}]{loudness}{fades}[a]"


def audio_codec_args():
    return ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]


def parse_box(text, name):
    if not text:
        return None

    parts = text.replace(" ", "").split(":")

    if len(parts) != 4 or not all(part.isdigit() for part in parts):
        sys.exit(
            f"{name}: ожидается формат ширина:высота:x:y в пикселях, "
            f"получено {text!r}"
        )

    width, height, x, y = (int(part) for part in parts)

    if width < 2 or height < 2:
        sys.exit(f"{name}: ширина и высота должны быть больше нуля.")

    return width, height, x, y


def timecode(seconds):
    total = int(round(seconds))
    return f"{total // 3600:d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def short_clock(seconds):
    total = int(round(seconds))
    return f"{total // 60:02d}:{total % 60:02d}"


# ---------------------------------------------------------
# Горизонтальные клипы
# ---------------------------------------------------------

def horizontal_graph(args, duration):
    if args.max_height > 0:
        video = (
            f"[0:v:0]scale=-2:min(ih\\,{args.max_height}):flags=lanczos,"
            "setsar=1[v]"
        )
    else:
        video = "[0:v:0]setsar=1[v]"

    return video + ";" + audio_graph(args, duration)


def render_horizontal(args, candidates):
    clips_dir = Path(args.out_dir)
    clips_dir.mkdir(parents=True, exist_ok=True)

    game_map = cam_map = None

    if args.layout == "pip":
        game_map, cam_map = check_parts(args)
        print(f"Раскладка: игра + вебка в углу ({args.pip_corner}, "
              f"{args.pip_width} px)")

    for index, candidate in enumerate(candidates, start=1):
        clip_id = candidate["_output_id"]
        start = float(candidate["start"])
        end = float(candidate["end"])
        duration = end - start

        print("=" * 50)
        print(f"[{index}/{len(candidates)}] {clip_id}: "
              f"{timecode(start)} ({duration:.1f} сек.)", flush=True)

        output = clips_dir / f"{clip_id}.mp4"

        if args.layout == "pip":
            render_from_parts(
                args, game_map, cam_map, candidate, output,
                render_pip_segment, 0.0,
            )
            continue

        command = (
            ["ffmpeg", "-hide_banner", "-y"]
            + input_args(args, start)
            + ["-t", f"{duration:.3f}"]
            + ["-filter_complex", horizontal_graph(args, duration)]
            + ["-map", "[v]", "-map", "[a]"]
            + video_codec_args(args.encoder, args.crf)
            + audio_codec_args()
            + ["-movflags", "+faststart", str(output)]
        )

        run(command, clip_id)

    # Склейка в хронологическом порядке.
    list_path = clips_dir / "concat.txt"
    lines = [f"file '{c['_output_id']}.mp4'" for c in candidates]
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    cut_output = Path(args.cut_output)
    cut_output.parent.mkdir(parents=True, exist_ok=True)

    if cut_output.exists():
        cut_output.unlink()

    print("\nСклейка клипов без перекодирования...", flush=True)

    copy_command = [
        "ffmpeg", "-hide_banner", "-y",
        "-f", "concat", "-safe", "0",
        "-i", str(list_path),
        "-c", "copy",
        str(cut_output),
    ]

    result = subprocess.run(copy_command, cwd=ROOT)

    if result.returncode != 0 or not cut_output.exists():
        print("Склейка без перекодирования не удалась, пересобираю...")

        if cut_output.exists():
            cut_output.unlink()

        run(
            [
                "ffmpeg", "-hide_banner", "-y",
                "-f", "concat", "-safe", "0",
                "-i", str(list_path),
            ]
            + video_codec_args(args.encoder, args.crf)
            + audio_codec_args()
            + [str(cut_output)],
            "concat",
        )

    write_timecodes(args, candidates)
    write_highlights_srt(args, candidates, clips_dir)

    print(f"\nСклеенный ролик: {cut_output}")


def write_timecodes(args, candidates):
    if not args.timecodes_output:
        return

    path = Path(args.timecodes_output)
    path.parent.mkdir(parents=True, exist_ok=True)

    rows = [
        "Позиция в ролике | Время в стриме | Длит. | Оценка | ID | Текст",
        "-" * 78,
    ]

    position = 0.0

    for candidate in candidates:
        start = float(candidate["start"])
        duration = float(candidate["end"]) - start
        text = " ".join(str(candidate.get("text") or "").split())[:90]

        rows.append(
            f"{short_clock(position):>16} | {timecode(start):>14} | "
            f"{duration:5.1f} | {candidate.get('score', '')!s:>6} | "
            f"{candidate['_output_id']} | {text}"
        )

        position += duration

    rows.append("")
    rows.append(f"Итого: {short_clock(position)} ({position / 60:.1f} мин.)")

    path.write_text("\n".join(rows) + "\n", encoding="utf-8-sig")


# ---------------------------------------------------------
# Вертикальные клипы
# ---------------------------------------------------------

def vertical_graph(args, duration, layout, cam_box, game_box):
    if layout == "fit":
        video = (
            "[0:v:0]split=2[bgsrc][fgsrc];"
            "[bgsrc]scale=270:480:force_original_aspect_ratio=increase,"
            "crop=270:480,gblur=sigma=6,eq=brightness=-0.2,"
            "scale=1080:1920[bg];"
            "[fgsrc]scale=1080:-2:flags=lanczos,setsar=1[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[v]"
        )

    else:
        top_h, sub_h, cam_h = args.top_h, args.sub_h, args.cam_h
        blur_h = max(2, (top_h // 4) // 2 * 2)

        if game_box:
            gw, gh, gx, gy = game_box
            game_crop = f"crop={gw}:{gh}:{gx}:{gy},"
        else:
            game_crop = ""

        cw, ch, cx, cy = cam_box

        video = (
            "[0:v:0]split=2[gsrc][csrc];"
            f"[gsrc]{game_crop}split=2[g1][g2];"
            f"[g1]scale=270:{blur_h}:force_original_aspect_ratio=increase,"
            f"crop=270:{blur_h},gblur=sigma=6,eq=brightness=-0.2,"
            f"scale=1080:{top_h}[gbg];"
            f"[g2]scale=1080:{top_h}:force_original_aspect_ratio=decrease:"
            "flags=lanczos,setsar=1[gfg];"
            "[gbg][gfg]overlay=(W-w)/2:(H-h)/2[top];"
            "[top]pad=1080:1920:0:0:black[base];"
            f"[csrc]crop={cw}:{ch}:{cx}:{cy},"
            f"scale=1080:{cam_h}:force_original_aspect_ratio=increase:"
            f"flags=lanczos,crop=1080:{cam_h},setsar=1[cam];"
            f"[base][cam]overlay=0:{top_h + sub_h}[v]"
        )

    return video + ";" + audio_graph(args, duration)


def render_vertical(args, candidates):
    cam_box = parse_box(args.cam_box, "CAM_BOX")
    game_box = parse_box(args.game_box, "GAME_BOX")

    layout = args.layout

    if layout == "auto":
        if args.game_parts and args.cam_parts:
            layout = "sources"
        else:
            layout = "split" if cam_box else "fit"

    # Размеры зон по умолчанию зависят от раскладки.
    if layout == "sources":
        args.top_h = args.top_h or 1264
        args.cam_h = args.cam_h or 656
        args.sub_h = 0
        return render_vertical_sources(args, candidates)

    args.top_h = args.top_h or 960
    args.sub_h = args.sub_h if args.sub_h is not None else 240
    args.cam_h = args.cam_h or 720

    if layout == "split":
        if not cam_box:
            sys.exit("Для раскладки split нужен CAM_BOX.")

        if args.top_h + args.sub_h + args.cam_h != 1920:
            sys.exit(
                "TOP_H + SUB_H + CAM_H должны давать 1920 "
                f"(сейчас {args.top_h + args.sub_h + args.cam_h})."
            )

    print(f"Вертикальная раскладка: {layout}")

    transcript_path = Path(args.transcript)

    if not transcript_path.is_file():
        sys.exit(f"Не найден файл расшифровки: {transcript_path}")

    segments = json.loads(
        transcript_path.read_text(encoding="utf-8")
    ).get("segments", [])

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    srt_dir = Path(args.srt_dir)
    srt_dir.mkdir(parents=True, exist_ok=True)

    for index, candidate in enumerate(candidates, start=1):
        clip_id = candidate["_output_id"]
        start = float(candidate["start"])
        end = float(candidate["end"])
        duration = end - start

        print("=" * 50)
        print(f"[{index}/{len(candidates)}] {clip_id}: "
              f"{timecode(start)} ({duration:.1f} сек.)", flush=True)

        srt_text, subtitle_count = make_srt(candidate, segments)
        (srt_dir / f"{clip_id}.srt").write_text(
            srt_text, encoding="utf-8-sig"
        )
        print(f"SRT: {subtitle_count} субтитров", flush=True)

        output = out_dir / f"{clip_id}.mp4"

        command = (
            ["ffmpeg", "-hide_banner", "-y"]
            + input_args(args, start)
            + ["-t", f"{duration:.3f}"]
            + ["-filter_complex",
               vertical_graph(args, duration, layout, cam_box, game_box)]
            + ["-map", "[v]", "-map", "[a]"]
            + (["-r", str(args.fps)] if args.fps > 0 else [])
            + video_codec_args(args.encoder, args.crf)
            + audio_codec_args()
            + ["-movflags", "+faststart", str(output)]
        )

        run(command, clip_id)

    print(f"\nMP4: {out_dir}")
    print(f"SRT: {srt_dir}")


# ---------------------------------------------------------
# Вертикальные клипы из отдельных файлов gameplay_N / webcam_N
# ---------------------------------------------------------

def sources_top_chain(args, label):
    top_h = args.top_h

    if args.game_fill == "cover":
        return (
            f"[0:v:0]scale=1080:{top_h}:force_original_aspect_ratio=increase:"
            f"flags=lanczos,crop=1080:{top_h},setsar=1[{label}]"
        )

    if args.game_fill == "fit":
        return (
            f"[0:v:0]scale=1080:{top_h}:force_original_aspect_ratio=decrease:"
            f"flags=lanczos,pad=1080:{top_h}:(ow-iw)/2:(oh-ih)/2:black,"
            f"setsar=1[{label}]"
        )

    blur_h = max(2, (top_h // 4) // 2 * 2)

    return (
        "[0:v:0]split=2[g1][g2];"
        f"[g1]scale=270:{blur_h}:force_original_aspect_ratio=increase,"
        f"crop=270:{blur_h},gblur=sigma=6,eq=brightness=-0.2,"
        f"scale=1080:{top_h}[gbg];"
        f"[g2]scale=1080:{top_h}:force_original_aspect_ratio=decrease:"
        "flags=lanczos,setsar=1[gfg];"
        f"[gbg][gfg]overlay=(W-w)/2:(H-h)/2[{label}]"
    )


def sources_audio_chain(args, ginfo, cinfo, duration, fade_in, fade_out, loudnorm):
    fades = fades_filter(args, duration, fade_in, fade_out)
    loudness = f"loudnorm=I={loudnorm}:TP=-1.5:LRA=11," if loudnorm else ""

    if ginfo["has_audio"] and cinfo["has_audio"]:
        return (
            f"[0:a:0]volume={args.game_volume}[g];"
            f"[1:a:0]volume={args.mic_volume}[m];"
            "[g][m]amix=inputs=2:duration=longest,volume=2,"
            f"alimiter=limit=0.95,{loudness}{fades}[a]"
        )

    if ginfo["has_audio"]:
        return f"[0:a:0]{loudness}{fades}[a]"

    if cinfo["has_audio"]:
        return f"[1:a:0]{loudness}{fades}[a]"

    sys.exit("Ни в gameplay, ни в webcam нет звука.")


def render_sources_segment(args, ginfo, glocal, cinfo, clocal, duration,
                           output, fade_in, fade_out, loudnorm, label):
    cam_fps_filter = f",fps={ginfo['fps']}"

    video = (
        sources_top_chain(args, "top") + ";"
        f"[1:v:0]scale=1080:{args.cam_h}:force_original_aspect_ratio=increase:"
        f"flags=lanczos,crop=1080:{args.cam_h},setsar=1{cam_fps_filter}[cam];"
        "[top][cam]vstack=inputs=2,setsar=1[v]"
    )

    graph = video + ";" + sources_audio_chain(
        args, ginfo, cinfo, duration, fade_in, fade_out, loudnorm
    )

    command = (
        ["ffmpeg", "-hide_banner", "-y",
         "-ss", f"{glocal:.3f}", "-i", str(ginfo["path"]),
         "-ss", f"{clocal:.3f}", "-i", str(cinfo["path"]),
         "-t", f"{duration:.3f}",
         "-filter_complex", graph,
         "-map", "[v]", "-map", "[a]"]
        + (["-r", str(args.fps)] if args.fps > 0 else [])
        + video_codec_args(args.encoder, args.crf)
        + audio_codec_args()
        + ["-movflags", "+faststart", str(output)]
    )

    run(command, label)


def render_from_parts(args, game_map, cam_map, candidate, output,
                      segment_renderer, loudnorm):
    """
    Рендерит один клип из файлов-кусков. Если момент пересекает границу
    файлов, части рендерятся отдельно и склеиваются.
    """

    clip_id = candidate["_output_id"]
    start = float(candidate["start"])
    end = float(candidate["end"])

    intervals = split_interval(start, end, game_map, cam_map)

    if not intervals:
        sys.exit(f"{clip_id}: пустой интервал.")

    if len(intervals) == 1:
        a, b = intervals[0]
        _, ginfo, glocal = game_map.at(a)
        _, cinfo, clocal = cam_map.at(a)

        segment_renderer(
            args, ginfo, glocal, cinfo, clocal, b - a, output,
            True, True, loudnorm, clip_id,
        )
        return

    print(f"Клип пересекает границу файлов, частей: {len(intervals)}")

    temp_dir = output.parent / "_parts"
    temp_dir.mkdir(exist_ok=True)
    part_files = []

    for number, (a, b) in enumerate(intervals):
        _, ginfo, glocal = game_map.at(a)
        _, cinfo, clocal = cam_map.at(a)
        part_path = temp_dir / f"{clip_id}_{number}.mp4"

        segment_renderer(
            args, ginfo, glocal, cinfo, clocal, b - a, part_path,
            number == 0, number == len(intervals) - 1, 0.0,
            f"{clip_id} часть {number + 1}",
        )
        part_files.append(part_path)

    list_path = temp_dir / f"{clip_id}.txt"
    list_path.write_text(
        "\n".join(f"file '{p.name}'" for p in part_files) + "\n",
        encoding="utf-8",
    )

    joined = temp_dir / f"{clip_id}_joined.mp4"

    run(["ffmpeg", "-hide_banner", "-y", "-f", "concat", "-safe", "0",
         "-i", str(list_path), "-c", "copy", str(joined)], f"{clip_id} склейка")

    if loudnorm:
        run(["ffmpeg", "-hide_banner", "-y", "-i", str(joined),
             "-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy",
             "-af", f"loudnorm=I={loudnorm}:TP=-1.5:LRA=11",
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
             "-movflags", "+faststart", str(output)], f"{clip_id} громкость")
    else:
        joined.replace(output)

    for path in part_files + [list_path, joined]:
        if path.exists():
            path.unlink()

    if not any(temp_dir.iterdir()):
        temp_dir.rmdir()


def check_parts(args):
    if not args.game_parts or not args.cam_parts:
        sys.exit("Нужны --game-parts и --cam-parts.")

    for path in list(args.game_parts) + list(args.cam_parts):
        if not Path(path).is_file():
            sys.exit(f"Не найден файл: {path}")

    return (
        PartMap([Path(p) for p in args.game_parts], args.game_offset),
        PartMap([Path(p) for p in args.cam_parts], args.cam_offset),
    )


def render_vertical_sources(args, candidates):
    if args.top_h + args.cam_h != 1920:
        sys.exit(
            "Для раскладки sources TOP_H + CAM_H должны давать 1920 "
            f"(сейчас {args.top_h + args.cam_h}); полосы под субтитры нет."
        )

    if args.top_h % 2 or args.cam_h % 2:
        sys.exit(
            "TOP_H и CAM_H должны быть чётными (требование H.264), "
            f"сейчас {args.top_h} и {args.cam_h}."
        )

    game_map, cam_map = check_parts(args)

    print("Вертикальная раскладка: sources (геймплей сверху, вебка снизу)")
    print(f"gameplay: {game_map.total:.1f} сек. в {len(game_map.parts)} файлах, "
          f"webcam: {cam_map.total:.1f} сек. в {len(cam_map.parts)} файлах")

    transcript_path = Path(args.transcript)

    if not transcript_path.is_file():
        sys.exit(f"Не найден файл расшифровки: {transcript_path}")

    segments = json.loads(
        transcript_path.read_text(encoding="utf-8")
    ).get("segments", [])

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    srt_dir = Path(args.srt_dir)
    srt_dir.mkdir(parents=True, exist_ok=True)

    loudnorm = getattr(args, "loudnorm_i", 0.0)

    for index, candidate in enumerate(candidates, start=1):
        clip_id = candidate["_output_id"]
        start = float(candidate["start"])
        end = float(candidate["end"])

        print("=" * 50)
        print(f"[{index}/{len(candidates)}] {clip_id}: "
              f"{timecode(start)} ({end - start:.1f} сек.)", flush=True)

        srt_text, subtitle_count = make_srt(candidate, segments)
        (srt_dir / f"{clip_id}.srt").write_text(srt_text, encoding="utf-8-sig")
        print(f"SRT: {subtitle_count} субтитров", flush=True)

        render_from_parts(
            args, game_map, cam_map, candidate, out_dir / f"{clip_id}.mp4",
            render_sources_segment, loudnorm,
        )

    print(f"\nMP4: {out_dir}")
    print(f"SRT: {srt_dir}")


# ---------------------------------------------------------
# Горизонтальные клипы: игра + вебка в углу (из отдельных файлов)
# ---------------------------------------------------------

def pip_position(corner, margin):
    x = f"main_w-overlay_w-{margin}" if corner.endswith("r") else str(margin)
    y = f"main_h-overlay_h-{margin}" if corner.startswith("b") else str(margin)
    return x, y


def render_pip_segment(args, ginfo, glocal, cinfo, clocal, duration,
                       output, fade_in, fade_out, loudnorm, label):
    if args.max_height > 0:
        background = (
            f"[0:v:0]scale=-2:min(ih\\,{args.max_height}):flags=lanczos,"
            "setsar=1[bg]"
        )
    else:
        background = "[0:v:0]setsar=1[bg]"

    x, y = pip_position(args.pip_corner, args.pip_margin)

    video = (
        background + ";"
        f"[1:v:0]scale={args.pip_width}:-2:flags=lanczos,setsar=1,"
        f"fps={ginfo['fps']}[pip];"
        f"[bg][pip]overlay={x}:{y}[v]"
    )

    graph = video + ";" + sources_audio_chain(
        args, ginfo, cinfo, duration, fade_in, fade_out, loudnorm
    )

    command = (
        ["ffmpeg", "-hide_banner", "-y",
         "-ss", f"{glocal:.3f}", "-i", str(ginfo["path"]),
         "-ss", f"{clocal:.3f}", "-i", str(cinfo["path"]),
         "-t", f"{duration:.3f}",
         "-filter_complex", graph,
         "-map", "[v]", "-map", "[a]"]
        + video_codec_args(args.encoder, args.crf)
        + audio_codec_args()
        + ["-movflags", "+faststart", str(output)]
    )

    run(command, label)


def write_highlights_srt(args, candidates, clips_dir):
    """SRT для склеенного ролика: слова клипов со сдвигом на позицию клипа в ролике."""

    if not args.srt_output or not args.transcript:
        return

    transcript_path = Path(args.transcript)

    if not transcript_path.is_file():
        print(f"SRT хайлайтов пропущен: нет {transcript_path}")
        return

    segments = json.loads(
        transcript_path.read_text(encoding="utf-8")
    ).get("segments", [])

    # Позиции считаем по фактическим длительностям отрендеренных клипов.
    durations = []

    for candidate in candidates:
        clip_file = Path(clips_dir) / f"{candidate['_output_id']}.mp4"

        try:
            durations.append(probe_media(clip_file)["duration"])
        except SystemExit:
            durations.append(float(candidate["end"]) - float(candidate["start"]))

    text, count = build_srt(candidates, segments, durations)

    path = Path(args.srt_output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8-sig")

    print(f"SRT хайлайтов: {count} субтитров -> {path}")


# ---------------------------------------------------------
# main
# ---------------------------------------------------------

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--video", default="")
    common.add_argument("--candidates", required=True)
    common.add_argument("--out-dir", required=True)
    common.add_argument("--audio-source", choices=["video", "wavs"], default="video")
    common.add_argument("--audio-stream", type=int, default=0)
    common.add_argument("--mic", default="")
    common.add_argument("--game", default="")
    common.add_argument("--mic-volume", type=float, default=1.0)
    common.add_argument("--game-volume", type=float, default=0.7)
    common.add_argument("--encoder", default="libx264")
    common.add_argument("--crf", type=int, default=20)
    common.add_argument("--fade", type=float, default=0.08)

    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="mode", required=True)

    horizontal = sub.add_parser("horizontal", parents=[common])
    horizontal.add_argument("--layout", choices=["single", "pip"], default="single")
    horizontal.add_argument("--game-parts", nargs="*", default=[])
    horizontal.add_argument("--cam-parts", nargs="*", default=[])
    horizontal.add_argument("--game-offset", type=float, default=0.0)
    horizontal.add_argument("--cam-offset", type=float, default=0.0)
    horizontal.add_argument("--pip-width", type=int, default=420)
    horizontal.add_argument("--pip-corner", choices=["br", "bl", "tr", "tl"], default="br")
    horizontal.add_argument("--pip-margin", type=int, default=40)
    horizontal.add_argument("--transcript", default="")
    horizontal.add_argument("--srt-output", default="")
    horizontal.add_argument("--max-height", type=int, default=1080)
    horizontal.add_argument("--cut-output", required=True)
    horizontal.add_argument("--timecodes-output", default="")

    vertical = sub.add_parser("vertical", parents=[common])
    vertical.add_argument("--layout", choices=["auto", "fit", "split", "sources"], default="auto")
    vertical.add_argument("--game-parts", nargs="*", default=[])
    vertical.add_argument("--cam-parts", nargs="*", default=[])
    vertical.add_argument("--game-offset", type=float, default=0.0)
    vertical.add_argument("--cam-offset", type=float, default=0.0)
    vertical.add_argument("--game-fill", choices=["blur", "cover", "fit"], default="blur")
    vertical.add_argument("--game-box", default="")
    vertical.add_argument("--cam-box", default="")
    vertical.add_argument("--top-h", type=int, default=None)
    vertical.add_argument("--sub-h", type=int, default=None)
    vertical.add_argument("--cam-h", type=int, default=None)
    vertical.add_argument("--fps", type=int, default=0, help="0 = как в исходнике")
    vertical.add_argument(
        "--loudnorm-i",
        type=float,
        default=-14.0,
        help="Целевая громкость LUFS для каждого ролика (0 = выключить)",
    )
    vertical.add_argument("--transcript", required=True)
    vertical.add_argument("--srt-dir", required=True)

    return parser


def main():
    args = build_parser().parse_args()

    parts_mode = (
        (args.mode == "horizontal" and args.layout == "pip")
        or (args.mode == "vertical" and args.layout == "sources")
        or (args.mode == "vertical" and args.layout == "auto"
            and args.game_parts and args.cam_parts)
    )

    if not parts_mode:
        video = Path(args.video) if args.video else None

        if video is None or not video.is_file():
            sys.exit(f"Не найдено видео: {args.video!r}")

    if args.audio_source == "wavs":
        for label, value in (("mic", args.mic), ("game", args.game)):
            if not value or not Path(value).is_file():
                sys.exit(f"AUDIO_SOURCE=wavs: не найден файл {label}: {value!r}")

    candidates = load_candidates(Path(args.candidates))

    print(f"Клипов: {len(candidates)}")

    if args.audio_source == "video":
        print(f"Звук: из видео (поток a:{args.audio_stream})")
    else:
        print(f"Звук: микс wav (микрофон x{args.mic_volume}, игра x{args.game_volume})")

    print(f"Кодировщик: {args.encoder}, CRF {args.crf}")

    if args.mode == "horizontal":
        render_horizontal(args, candidates)
    else:
        render_vertical(args, candidates)


if __name__ == "__main__":
    main()
