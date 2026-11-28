#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Генерирует проекты для DaVinci Resolve (FCPXML + EDL), чтобы самому двигать
границы хайлайтов и TikTok.

Файлы в --out-dir:
  highlights.fcpxml   две таймлайна: «Хайлайты — авто» и «Хайлайты — все кандидаты»
                      (нарезка output.mp4; клипы ссылаются на ВЕСЬ файл, поэтому
                      границы можно свободно растягивать за пределы клипа)
  highlights_auto.edl запасной вариант: только склейка авто-хайлайтов
  tiktoks.fcpxml      по таймлайну 1080x1920 на каждый TikTok (геймплей сверху,
                      вебка снизу, без полосы под субтитры) + «TikTok — все кандидаты»
                      (нужны --game-parts и --cam-parts)
  candidates_overview.csv  все кандидаты с оценкой и текстом (для сортировки)
  README_resolve.txt  как импортировать
"""

import argparse
import csv
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from source_map import PartMap, probe_media, split_interval  # noqa: E402
from subtitles import build_srt  # noqa: E402


# ---------------------------------------------------------
# Время
# ---------------------------------------------------------

class Timebase:
    def __init__(self, fps):
        self.fps = Fraction(fps)
        self.num = self.fps.numerator
        self.den = self.fps.denominator

    def frames(self, seconds):
        return int(round(seconds * float(self.fps)))

    def t(self, frames):
        return f"{frames * self.den}/{self.num}s"

    def frame_duration(self):
        return f"{self.den}/{self.num}s"


def clock(seconds):
    total = int(round(seconds))
    return f"{total // 3600:d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def label_for(candidate, index=None):
    text = " ".join(str(candidate.get("text") or "").split())[:40]
    score = candidate.get("score")
    score_part = f" s{float(score):.0f}" if score is not None else ""
    prefix = f"{index:02d} " if index is not None else ""

    return f"{prefix}{clock(candidate['start'])}{score_part} {text}".strip()


# ---------------------------------------------------------
# Документ FCPXML
# ---------------------------------------------------------

class FcpxmlDoc:
    def __init__(self):
        self.root = ET.Element("fcpxml", version="1.8")
        self.resources = ET.SubElement(self.root, "resources")
        self.library = ET.SubElement(self.root, "library")
        self._counter = 0
        self._formats = {}
        self._assets = {}

    def _new_id(self):
        self._counter += 1
        return f"r{self._counter}"

    def format_id(self, width, height, fps):
        key = (width, height, Fraction(fps))

        if key not in self._formats:
            tb = Timebase(fps)
            fmt_id = self._new_id()
            ET.SubElement(
                self.resources, "format",
                id=fmt_id,
                frameDuration=tb.frame_duration(),
                width=str(width),
                height=str(height),
                colorSpace="1-1-1 (Rec. 709)",
            )
            self._formats[key] = fmt_id

        return self._formats[key]

    def asset_id(self, info):
        key = str(info["path"].resolve())

        if key not in self._assets:
            tb = Timebase(info["fps"])
            fmt_id = self.format_id(info["width"], info["height"], info["fps"])
            asset_id = self._new_id()

            attrs = {
                "id": asset_id,
                "name": info["path"].stem,
                "src": info["path"].resolve().as_uri(),
                "start": "0s",
                "duration": tb.t(tb.frames(info["duration"])),
                "format": fmt_id,
            }

            if info["has_video"]:
                attrs["hasVideo"] = "1"

            if info["has_audio"]:
                attrs["hasAudio"] = "1"
                attrs["audioSources"] = "1"
                attrs["audioChannels"] = str(info["audio_channels"] or 2)
                attrs["audioRate"] = str(info["audio_rate"] or 48000)

            ET.SubElement(self.resources, "asset", **attrs)
            self._assets[key] = asset_id

        return self._assets[key]

    def still_asset_id(self, path, width, height):
        """Статичная картинка (вотермарка) как ресурс."""

        key = ("still", str(Path(path).resolve()))

        if key not in self._assets:
            fmt_id = self._new_id()
            ET.SubElement(
                self.resources, "format",
                id=fmt_id,
                name="FFVideoFormatRateUndefined",
                width=str(width),
                height=str(height),
                colorSpace="1-1-1 (Rec. 709)",
            )

            asset_id = self._new_id()
            ET.SubElement(
                self.resources, "asset",
                id=asset_id,
                name=Path(path).stem,
                src=Path(path).resolve().as_uri(),
                start="0s",
                duration="0s",
                hasVideo="1",
                format=fmt_id,
            )
            self._assets[key] = asset_id

        return self._assets[key]

    def add_event(self, name):
        return ET.SubElement(self.library, "event", name=name)

    def add_project(self, event, name, format_id, tb):
        project = ET.SubElement(event, "project", name=name)
        sequence = ET.SubElement(
            project, "sequence",
            format=format_id,
            duration="0s",
            tcStart="0s",
            tcFormat="NDF",
            audioLayout="stereo",
            audioRate="48k",
        )
        spine = ET.SubElement(sequence, "spine")
        return sequence, spine

    def save(self, path):
        ET.indent(self.root, space="  ")
        text = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<!DOCTYPE fcpxml>\n"
            + ET.tostring(self.root, encoding="unicode")
            + "\n"
        )
        Path(path).write_text(text, encoding="utf-8")


# ---------------------------------------------------------
# Вотермарка и субтитры
# ---------------------------------------------------------

WATERMARK_W = 840
WATERMARK_H = 120


def find_font():
    candidates = [
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]

    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate

    return None


def escape_drawtext(text):
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
    )


def make_watermark_png(path, text):
    """Прозрачный PNG с текстом (белый с тёмной обводкой). Требует ffmpeg."""

    font = find_font()

    if not font:
        print("ВНИМАНИЕ: не найден шрифт для вотермарки, она пропущена.")
        return False

    font_arg = font.replace(":", "\\:")

    drawtext = (
        f"drawtext=fontfile='{font_arg}':text='{escape_drawtext(text)}':"
        "fontcolor=white:fontsize=76:borderw=5:bordercolor=black@0.9:"
        "x=(w-text_w)/2:y=(h-text_h)/2"
    )

    result = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi",
            "-i", f"color=c=black@0.0:s={WATERMARK_W}x{WATERMARK_H},format=rgba",
            "-vf", drawtext,
            "-frames:v", "1",
            str(path),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )

    if result.returncode != 0 or not Path(path).is_file():
        print("ВНИМАНИЕ: не удалось создать вотермарку:\n" + result.stderr[-400:])
        return False

    return True


def place_clip(seq_w, seq_h, media_w, media_h, target_w, center_x, center_y):
    """scale и position (1 единица = 1% высоты кадра) для клипа заданной ширины."""

    fit = min(seq_w / media_w, seq_h / media_h)
    scale = target_w / (media_w * fit)
    unit = seq_h / 100.0

    return (
        round(scale, 4),
        round((center_x - seq_w / 2) / unit, 3),
        round((seq_h / 2 - center_y) / unit, 3),
    )


def add_watermark_clip(doc, parent, args, offset, duration, transform):
    """Подключённый клип-картинка (lane 2) с вотермаркой на время родительского клипа."""

    scale, pos_x, pos_y = transform

    clip = ET.SubElement(
        parent, "video",
        ref=doc.still_asset_id(args.watermark_png, WATERMARK_W, WATERMARK_H),
        lane="2",
        offset=offset,
        name="watermark",
        duration=duration,
    )

    ET.SubElement(clip, "adjust-conform", type="fit")
    ET.SubElement(
        clip, "adjust-transform",
        position=f"{pos_x} {pos_y}",
        scale=f"{scale} {scale}",
    )


def watermark_next_to_pip(args, seq_w, seq_h, cam_info):
    """Вотермарка в ширину вебки, вплотную к ней (над камерой внизу, под камерой вверху)."""

    fit = min(seq_w / cam_info["width"], seq_h / cam_info["height"])
    shown_w = cam_info["width"] * fit
    shown_h = cam_info["height"] * fit

    ratio = seq_h / 1080.0
    pip_w = args.pip_width * ratio
    margin = args.pip_margin * ratio
    gap = 8 * ratio

    pip_h = shown_h * (pip_w / shown_w)
    mark_h = pip_w * WATERMARK_H / WATERMARK_W

    center_x = seq_w - margin - pip_w / 2 if args.pip_corner.endswith("r") else margin + pip_w / 2

    if args.pip_corner.startswith("b"):
        cam_top = seq_h - margin - pip_h
        center_y = cam_top - gap - mark_h / 2
    else:
        cam_bottom = margin + pip_h
        center_y = cam_bottom + gap + mark_h / 2

    return place_clip(seq_w, seq_h, WATERMARK_W, WATERMARK_H, pip_w, center_x, center_y)


def watermark_in_vertical(args):
    """Вотермарка в верхнем правом углу зоны вебки TikTok."""

    width = 520
    height = width * WATERMARK_H / WATERMARK_W

    center_x = 1080 - 30 - width / 2
    center_y = args.top_h + 24 + height / 2

    return place_clip(1080, 1920, WATERMARK_W, WATERMARK_H, width, center_x, center_y)


def safe_file_name(text):
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in text).strip("_")


def write_timeline_srt(directory, name, candidates, segments):
    text, count = build_srt(candidates, segments)
    path = Path(directory) / f"{safe_file_name(name)}.srt"
    path.write_text(text, encoding="utf-8-sig")
    return path, count


# ---------------------------------------------------------
# Горизонтальные таймлайны из output.mp4
# ---------------------------------------------------------

def add_marker(clip, tb, source_frame, clip_start_fr, clip_dur_fr, text):
    if not (clip_start_fr <= source_frame < clip_start_fr + clip_dur_fr):
        return

    ET.SubElement(
        clip, "marker",
        start=tb.t(source_frame),
        duration=tb.t(1),
        value=text,
    )


def build_horizontal_project(doc, event, name, candidates, video_info):
    tb = Timebase(video_info["fps"])
    fmt_id = doc.format_id(video_info["width"], video_info["height"], video_info["fps"])
    asset_id = doc.asset_id(video_info)

    sequence, spine = doc.add_project(event, name, fmt_id, tb)

    position = 0

    for index, candidate in enumerate(candidates, start=1):
        start_fr = tb.frames(candidate["start"])
        end_fr = tb.frames(candidate["end"])
        duration_fr = max(1, end_fr - start_fr)

        clip = ET.SubElement(
            spine, "asset-clip",
            ref=asset_id,
            offset=tb.t(position),
            name=label_for(candidate, index),
            start=tb.t(start_fr),
            duration=tb.t(duration_fr),
            tcFormat="NDF",
        )

        core = candidate.get("core_start_audio")

        if core is not None:
            add_marker(
                clip, tb, tb.frames(float(core)), start_fr, duration_fr,
                " ".join(str(candidate.get("text") or "").split())[:100]
                or candidate.get("id", ""),
            )

        position += duration_fr

    sequence.set("duration", tb.t(position))

    return position / float(tb.fps)


def write_edl(path, title, candidates, video_info):
    tb = Timebase(video_info["fps"])
    fps_int = int(round(float(tb.fps)))

    def tc(frames):
        seconds, frame = divmod(frames, fps_int)
        return (
            f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:"
            f"{seconds % 60:02d}:{frame:02d}"
        )

    record = 3600 * fps_int  # таймлайн Resolve по умолчанию начинается с 01:00:00:00
    lines = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]

    for index, candidate in enumerate(candidates, start=1):
        start_fr = tb.frames(candidate["start"])
        end_fr = tb.frames(candidate["end"])
        duration_fr = max(1, end_fr - start_fr)

        lines.append(
            f"{index:03d}  {'OUTPUT':<8} AA/V  C        "
            f"{tc(start_fr)} {tc(start_fr + duration_fr)} "
            f"{tc(record)} {tc(record + duration_fr)}"
        )
        lines.append(f"* FROM CLIP NAME: {video_info['path'].name}")
        lines.append(f"* COMMENT: {label_for(candidate, index)}")
        lines.append("")

        record += duration_fr

    Path(path).write_text("\n".join(lines), encoding="utf-8")


# ---------------------------------------------------------
# Горизонтальные таймлайны: игра + вебка в углу (из кусков)
# ---------------------------------------------------------

def pip_geometry(args, seq_w, seq_h, cam_info):
    """scale и position вебки для PiP в углу (единица position = 1% высоты кадра)."""

    fit = min(seq_w / cam_info["width"], seq_h / cam_info["height"])
    shown_w = cam_info["width"] * fit
    shown_h = cam_info["height"] * fit

    ratio = seq_h / 1080.0  # pip_width задан для кадра высотой 1080
    pip_w = args.pip_width * ratio
    margin = args.pip_margin * ratio

    scale = pip_w / shown_w
    pip_h = shown_h * scale

    center_x = seq_w - margin - pip_w / 2 if args.pip_corner.endswith("r") else margin + pip_w / 2
    center_y = seq_h - margin - pip_h / 2 if args.pip_corner.startswith("b") else margin + pip_h / 2

    unit = seq_h / 100.0

    return (
        round(scale, 4),
        round((center_x - seq_w / 2) / unit, 3),
        round((seq_h / 2 - center_y) / unit, 3),
    )


def build_horizontal_parts_project(doc, event, name, candidates, game_map, cam_map, args):
    first = game_map.parts[0]
    seq_w, seq_h = first["width"], first["height"]
    tb = Timebase(first["fps"])
    fmt_id = doc.format_id(seq_w, seq_h, first["fps"])

    sequence, spine = doc.add_project(event, name, fmt_id, tb)

    position = 0

    for index, candidate in enumerate(candidates, start=1):
        start = float(candidate["start"])
        end = float(candidate["end"])
        first_clip = None

        for a, b in split_interval(start, end, game_map, cam_map):
            _, ginfo, glocal = game_map.at(a)
            _, cinfo, clocal = cam_map.at(a)

            duration_fr = max(1, tb.frames(b) - tb.frames(a))

            gtb = Timebase(ginfo["fps"])
            ctb = Timebase(cinfo["fps"])

            game_start = gtb.t(gtb.frames(glocal))

            game_clip = ET.SubElement(
                spine, "asset-clip",
                ref=doc.asset_id(ginfo),
                offset=tb.t(position),
                name=label_for(candidate, index),
                start=game_start,
                duration=tb.t(duration_fr),
                tcFormat="NDF",
            )

            if first_clip is None:
                first_clip = game_clip

            cam_clip = ET.SubElement(
                game_clip, "asset-clip",
                ref=doc.asset_id(cinfo),
                lane="1",
                offset=game_start,
                name="webcam",
                start=ctb.t(ctb.frames(clocal)),
                duration=tb.t(duration_fr),
                tcFormat="NDF",
            )

            scale, pos_x, pos_y = pip_geometry(args, seq_w, seq_h, cinfo)

            ET.SubElement(cam_clip, "adjust-conform", type="fit")
            ET.SubElement(
                cam_clip, "adjust-transform",
                position=f"{pos_x} {pos_y}",
                scale=f"{scale} {scale}",
            )

            if args.watermark_png:
                add_watermark_clip(
                    doc, game_clip, args, game_start, tb.t(duration_fr),
                    watermark_next_to_pip(args, seq_w, seq_h, cinfo),
                )

            position += duration_fr

        core = candidate.get("core_start_audio")

        if first_clip is not None and core is not None:
            _, ginfo, glocal_core = game_map.at(float(core))
            gtb = Timebase(ginfo["fps"])
            text = " ".join(str(candidate.get("text") or "").split())[:100]
            ET.SubElement(
                first_clip, "marker",
                start=gtb.t(gtb.frames(glocal_core)),
                duration=gtb.t(1),
                value=text or candidate.get("id", ""),
            )

    sequence.set("duration", tb.t(position))

    return position / float(tb.fps)


# ---------------------------------------------------------
# Вертикальные таймлайны из gameplay_N + webcam_N
# ---------------------------------------------------------

UNIT_PX = 1920 / 100.0  # единица position в FCPXML = 1% высоты кадра


def transform_values(info, region_h, region_center_from_top, mode):
    """scale и position для клипа в области 1080 x region_h."""

    fit = min(1080 / info["width"], 1920 / info["height"])
    shown_w = info["width"] * fit
    shown_h = info["height"] * fit

    if mode == "cover":
        scale = max(1080 / shown_w, region_h / shown_h)
    else:
        scale = min(1080 / shown_w, region_h / shown_h)

    # положительный y в FCPXML - вверх от центра кадра
    offset_px = 960 - region_center_from_top
    position_y = offset_px / UNIT_PX

    return round(scale, 4), round(position_y, 3)


def build_vertical_project(doc, event, name, candidates, game_map, cam_map, args):
    game_fps = game_map.parts[0]["fps"]
    tb = Timebase(game_fps)
    fmt_id = doc.format_id(1080, 1920, game_fps)

    sequence, spine = doc.add_project(event, name, fmt_id, tb)

    position = 0

    for index, candidate in enumerate(candidates, start=1):
        start = float(candidate["start"])
        end = float(candidate["end"])
        first_clip = None

        for a, b in split_interval(start, end, game_map, cam_map):
            _, ginfo, glocal = game_map.at(a)
            _, cinfo, clocal = cam_map.at(a)

            duration_fr = max(1, tb.frames(b) - tb.frames(a))

            gtb = Timebase(ginfo["fps"])
            ctb = Timebase(cinfo["fps"])

            game_start = gtb.t(gtb.frames(glocal))

            game_clip = ET.SubElement(
                spine, "asset-clip",
                ref=doc.asset_id(ginfo),
                offset=tb.t(position),
                name=label_for(candidate, index),
                start=game_start,
                duration=tb.t(duration_fr),
                tcFormat="NDF",
            )

            if first_clip is None:
                first_clip = game_clip

            game_scale, game_y = transform_values(
                ginfo, args.top_h, args.top_h / 2, args.game_fill
            )

            ET.SubElement(game_clip, "adjust-conform", type="fit")
            ET.SubElement(
                game_clip, "adjust-transform",
                position=f"0 {game_y}",
                scale=f"{game_scale} {game_scale}",
            )

            cam_clip = ET.SubElement(
                game_clip, "asset-clip",
                ref=doc.asset_id(cinfo),
                lane="1",
                offset=game_start,
                name="webcam",
                start=ctb.t(ctb.frames(clocal)),
                duration=tb.t(duration_fr),
                tcFormat="NDF",
            )

            cam_scale, cam_y = transform_values(
                cinfo, args.cam_h, args.top_h + args.cam_h / 2, "cover"
            )

            ET.SubElement(cam_clip, "adjust-conform", type="fit")
            ET.SubElement(
                cam_clip, "adjust-transform",
                position=f"0 {cam_y}",
                scale=f"{cam_scale} {cam_scale}",
            )

            if args.watermark_png:
                add_watermark_clip(
                    doc, game_clip, args, game_start, tb.t(duration_fr),
                    watermark_in_vertical(args),
                )

            position += duration_fr

        if first_clip is not None:
            core = candidate.get("core_start_audio")
            text = " ".join(str(candidate.get("text") or "").split())[:100]

            if core is not None:
                _, ginfo, glocal_core = game_map.at(float(core))
                gtb = Timebase(ginfo["fps"])
                ET.SubElement(
                    first_clip, "marker",
                    start=gtb.t(gtb.frames(glocal_core)),
                    duration=gtb.t(1),
                    value=text or candidate.get("id", ""),
                )

    sequence.set("duration", tb.t(position))

    return position / float(tb.fps)


# ---------------------------------------------------------
# Остальное
# ---------------------------------------------------------

def load_candidates(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    items = data.get("candidates") or []

    for item in items:
        item["start"] = float(item["start"])
        item["end"] = float(item["end"])

    return sorted(items, key=lambda c: c["start"])


def write_overview(path, all_candidates, selected, tiktoks):
    def inside(candidate, items):
        middle = (candidate["start"] + candidate["end"]) / 2
        return any(i["start"] <= middle <= i["end"] for i in items)

    rows = sorted(all_candidates, key=lambda c: -float(c.get("score") or 0))

    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow([
            "id", "время в стриме", "начало, сек", "длина, сек",
            "оценка", "в хайлайтах", "в TikTok", "текст",
        ])

        for c in rows:
            writer.writerow([
                c.get("id", ""),
                clock(c["start"]),
                f"{c['start']:.1f}",
                f"{c['end'] - c['start']:.1f}",
                c.get("score", ""),
                "да" if inside(c, selected) else "",
                "да" if inside(c, tiktoks) else "",
                " ".join(str(c.get("text") or "").split())[:200],
            ])


README = """ИМПОРТ В DAVINCI RESOLVE
========================

1. Создайте проект в Resolve. Частота кадров проекта должна совпадать с исходником
   (File > Project Settings > Timeline frame rate).
2. File > Import > Timeline... и выберите highlights.fcpxml (и/или tiktoks.fcpxml).
   Если Resolve спросит про пути к медиа, укажите папку с исходниками.
3. В Media Pool появятся таймлайны:
   - «Хайлайты — авто»: то, что выбрал скрипт (хронологически).
   - «Хайлайты — все кандидаты»: каждый найденный момент отдельным клипом;
     удаляйте лишнее, перетаскивайте нужное в «авто».
   - TikTok: по таймлайну 1080x1920 на каждый ролик и «TikTok — все кандидаты».
4. Границы двигаются обычным Trim: клипы ссылаются на целые файлы, так что
   начало и конец можно растягивать сколько угодно.
5. Маркер в клипе показывает основной момент (текст из расшифровки).
6. В candidates_overview.csv лежат все кандидаты с оценкой, их удобно сортировать.

ВОТЕРМАРКА
  На каждом клипе отдельным клипом лежит watermark.png (lane 2): в хайлайтах вплотную
  к вебке, в TikTok в правом верхнем углу зоны вебки. Чтобы заменить на свой логотип,
  подмените файл watermark.png (в Resolve: правый клик по клипу > Relink Selected Clips)
  либо создайте проект заново с другим текстом.

СУБТИТРЫ (папка subtitles)
  Для каждого таймлайна есть SRT с тем же названием (пробелы и тире заменены на _).
  Откройте таймлайн и выберите
  File > Import > Subtitle... (Resolve 18.5 и новее): появится дорожка субтитров
  с правильными таймингами. Если границы клипов вы двигали, тайминги нужно будет
  подправить: SRT рассчитан под клипы, как их выбрал скрипт.

Если FCPXML не открылся, используйте highlights_auto.edl:
  - сначала импортируйте output.mp4 в Media Pool;
  - File > Import > Timeline > Pre-Conform with the cuts from an EDL...
  - выберите highlights_auto.edl.

Что проверить в TikTok-таймлайнах: положение и масштаб геймплея и вебки задаются
расчётом; если смещены, поправьте в Inspector (Transform: Position/Zoom),
остальные клипы подтянутся копированием атрибутов (Paste Attributes).
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--video", default="",
                        help="output.mp4; если не задан, хайлайты строятся из --game-parts + --cam-parts")
    parser.add_argument("--all", required=True, help="candidates.json")
    parser.add_argument("--selected", required=True, help="expanded_candidates.json")
    parser.add_argument("--tiktoks", required=True, help="tiktok_candidates.json")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--game-parts", nargs="*", default=[])
    parser.add_argument("--cam-parts", nargs="*", default=[])
    parser.add_argument("--game-offset", type=float, default=0.0)
    parser.add_argument("--cam-offset", type=float, default=0.0)
    parser.add_argument("--top-h", type=int, default=1264)
    parser.add_argument("--cam-h", type=int, default=656)
    parser.add_argument("--game-fill", choices=["fit", "cover", "blur"], default="blur")
    parser.add_argument("--pip-width", type=int, default=420)
    parser.add_argument("--pip-corner", choices=["br", "bl", "tr", "tl"], default="br")
    parser.add_argument("--pip-margin", type=int, default=40)
    parser.add_argument("--transcript", default="",
                        help="расшифровка микрофона (WhisperX json) для файлов субтитров")
    parser.add_argument("--watermark-text", default="",
                        help="текст вотермарки (например @channel); пусто: без вотермарки")
    args = parser.parse_args()

    if args.top_h + args.cam_h != 1920:
        sys.exit(f"TOP_H + CAM_H должны давать 1920 (сейчас {args.top_h + args.cam_h}).")

    if args.game_fill == "blur":
        args.game_fill = "fit"  # размытый фон в FCPXML не задать, фон добавьте сами

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    all_candidates = load_candidates(args.all)
    selected = load_candidates(args.selected)
    tiktoks = load_candidates(args.tiktoks)

    parts_given = bool(args.game_parts and args.cam_parts)

    video_info = None

    if args.video:
        video = Path(args.video)

        if not video.is_file():
            sys.exit(f"Не найдено видео: {video}")

        video_info = probe_media(video)

        if not video_info["has_video"]:
            sys.exit("В видео нет видеопотока.")

    elif not parts_given:
        sys.exit("Нужен --video либо пара --game-parts и --cam-parts.")

    game_map = cam_map = None

    if parts_given:
        game_map = PartMap([Path(p) for p in args.game_parts], args.game_offset)
        cam_map = PartMap([Path(p) for p in args.cam_parts], args.cam_offset)

        print("Проверка кусков:")

        if video_info:
            print(f"  output.mp4:   {video_info['duration']:.1f} сек.")

        print(f"  gameplay:     {game_map.total:.1f} сек. ({len(game_map.parts)} шт.)")
        print(f"  webcam:       {cam_map.total:.1f} сек. ({len(cam_map.parts)} шт.)")

        reference = video_info["duration"] if video_info else game_map.total

        for label, total in (("gameplay", game_map.total), ("webcam", cam_map.total)):
            if abs(total - reference) > 2.0:
                print(f"  ВНИМАНИЕ: сумма длин {label} отличается "
                      f"на {total - reference:+.1f} сек. "
                      "Проверьте порядок файлов и GAME_OFFSET/CAM_OFFSET.")

    # --- вотермарка ---
    args.watermark_png = None

    if args.watermark_text.strip():
        png_path = out_dir / "watermark.png"

        if make_watermark_png(png_path, args.watermark_text.strip()):
            args.watermark_png = png_path
            print(f"Вотермарка: {png_path} (текст {args.watermark_text.strip()!r})")

    # --- хайлайты ---
    doc = FcpxmlDoc()
    event = doc.add_event("Хайлайты")

    if video_info:
        auto_len = build_horizontal_project(doc, event, "Хайлайты — авто", selected, video_info)
        build_horizontal_project(doc, event, "Хайлайты — все кандидаты", all_candidates, video_info)
        write_edl(out_dir / "highlights_auto.edl", "Highlights auto", selected, video_info)
    else:
        auto_len = build_horizontal_parts_project(
            doc, event, "Хайлайты — авто", selected, game_map, cam_map, args)
        build_horizontal_parts_project(
            doc, event, "Хайлайты — все кандидаты", all_candidates, game_map, cam_map, args)

    doc.save(out_dir / "highlights.fcpxml")

    print(f"highlights.fcpxml: авто {len(selected)} клипов, {auto_len / 60:.1f} мин.; "
          f"все кандидаты: {len(all_candidates)}")

    # --- TikTok ---
    if parts_given:
        tdoc = FcpxmlDoc()
        tevent = tdoc.add_event("TikTok")

        for index, candidate in enumerate(tiktoks, start=1):
            build_vertical_project(
                tdoc, tevent, f"TT {index:02d} {candidate.get('id', '')}",
                [candidate], game_map, cam_map, args,
            )

        build_vertical_project(
            tdoc, tevent, "TikTok — все кандидаты", all_candidates,
            game_map, cam_map, args,
        )

        tdoc.save(out_dir / "tiktoks.fcpxml")
        print(f"tiktoks.fcpxml: {len(tiktoks)} таймлайнов + «все кандидаты»")
    else:
        print("\nTikTok-таймлайны пропущены: не заданы GAMEPLAY_PARTS и WEBCAM_PARTS.")

    # --- субтитры под каждый таймлайн (импорт в Resolve: File > Import > Subtitle) ---
    if args.transcript and Path(args.transcript).is_file():
        segments = json.loads(
            Path(args.transcript).read_text(encoding="utf-8")
        ).get("segments", [])

        srt_dir = out_dir / "subtitles"
        srt_dir.mkdir(exist_ok=True)

        write_timeline_srt(srt_dir, "Хайлайты — авто", selected, segments)
        write_timeline_srt(srt_dir, "Хайлайты — все кандидаты", all_candidates, segments)
        total = 2

        if parts_given:
            for index, candidate in enumerate(tiktoks, start=1):
                write_timeline_srt(
                    srt_dir, f"TT {index:02d} {candidate.get('id', '')}",
                    [candidate], segments,
                )
                total += 1

            write_timeline_srt(srt_dir, "TikTok — все кандидаты", all_candidates, segments)
            total += 1

        print(f"Субтитры: {total} файлов SRT в {srt_dir}")
    else:
        print("Субтитры пропущены: не задан --transcript.")

    write_overview(out_dir / "candidates_overview.csv", all_candidates, selected, tiktoks)
    (out_dir / "README_resolve.txt").write_text(README, encoding="utf-8-sig")

    print(f"\nПапка проекта Resolve: {out_dir}")


if __name__ == "__main__":
    main()
