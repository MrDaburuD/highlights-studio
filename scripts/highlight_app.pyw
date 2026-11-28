#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Highlights Studio: окно для запуска конвейера хайлайтов и TikTok.

Вместо длинной команды в консоли: выбираете файлы игры и вебки, режим и
параметры, нажимаете «Запустить». Можно собрать очередь из нескольких стримов.

Движок: scripts/run_pipeline_parts.sh (запускается через Git Bash).

Запуск без окна (для проверки или планировщика):
    python highlight_app.pyw --project "C:\\path\\to\\project" --run job.json
где job.json содержит одно задание или список заданий.
"""

import argparse
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

IS_WINDOWS = os.name == "nt"
APP_TITLE = "Highlights Studio — хайлайты и TikTok"
SCRIPT_DIR = Path(__file__).resolve().parent

MODE_PROJECT = "project"
MODE_RENDER = "render"

DEFAULT_JOB = {
    "name": "",
    "game": [],
    "cam": [],
    "mode": MODE_PROJECT,
    "minutes": 15,
    "tolerance": 2,
    "tiktok_min": 5,
    "tiktok_max": 8,
    "top_h": 1264,
    "cam_h": 656,
    "pip_corner": "br",
    "game_fill": "blur",
    "whisper_model": "small",
    "encoder": "libx264",
    "game_volume": 0.7,
    "mic_volume": 1.0,
    "watermark": "",
}

STAGE_RE = re.compile(r"ЭТАП\s+(\d+)\s*/\s*(\d+)")
FFMPEG_STATS_RE = re.compile(r"^\s*(frame=|size=|\d+\s+frames)")


# ---------------------------------------------------------
# Настройки
# ---------------------------------------------------------

def default_project_dir():
    if SCRIPT_DIR.name.lower() == "scripts":
        return str(SCRIPT_DIR.parent)

    return str(Path.cwd())


def read_local_env(project):
    """Читает KEY=VALUE из config.local.env (личные настройки проекта)."""

    values = {}

    try:
        text = (Path(project) / "config.local.env").read_text(encoding="utf-8-sig")
    except OSError:
        return values

    for line in text.splitlines():
        line = line.strip()

        if not line or line.startswith("#") or "=" not in line:
            continue

        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")

        # значения вида ${VAR-по_умолчанию} берём как по_умолчанию
        match = re.fullmatch(r"\$\{[A-Za-z_]+:?-(.*)\}", value)
        values[key.strip()] = match.group(1) if match else value

    return values


def settings_file():
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "HighlightsStudio" / "settings.json"


def default_settings():
    project = default_project_dir()
    local = read_local_env(project)

    job = dict(DEFAULT_JOB)
    job["watermark"] = local.get("WATERMARK_TEXT", "")

    return {
        "project": project,
        "venv_activate": local.get("WHISPERX_VENV_ACTIVATE", ""),
        "bash": "",
        "job": job,
        "queue": [],
    }


def load_settings():
    settings = default_settings()

    try:
        data = json.loads(settings_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return settings

    if isinstance(data, dict):
        for key in ("project", "venv_activate", "bash"):
            if isinstance(data.get(key), str):
                settings[key] = data[key]

        if isinstance(data.get("job"), dict):
            settings["job"].update(data["job"])

        if isinstance(data.get("queue"), list):
            settings["queue"] = [j for j in data["queue"] if isinstance(j, dict)]

    return settings


def save_settings(settings):
    path = settings_file()

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(settings, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


# ---------------------------------------------------------
# Движок: задание -> окружение -> запуск bash-скрипта
# ---------------------------------------------------------

def sanitize_name(text):
    cleaned = re.sub(r"[^\w.-]+", "_", text.strip(), flags=re.UNICODE).strip("._")
    return cleaned or "run"


def to_bash_path(path, project):
    """Путь относительно проекта, если файл внутри него, иначе абсолютный с /."""

    p = Path(path)

    try:
        return p.resolve().relative_to(Path(project).resolve()).as_posix()
    except (ValueError, OSError):
        return str(p).replace("\\", "/")


def find_bash(custom=""):
    if custom and Path(custom).is_file():
        return custom

    if not IS_WINDOWS:
        return shutil.which("bash")

    candidates = [
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files (x86)\Git\bin\bash.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Git", "bin", "bash.exe"),
    ]

    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate

    found = shutil.which("bash")

    # bash из System32 это WSL, он нам не подходит
    if found and "system32" not in found.lower():
        return found

    return None


def validate_job(job, project):
    errors = []

    if not Path(project, "scripts", "run_pipeline_parts.sh").is_file():
        errors.append(f"В папке проекта нет scripts/run_pipeline_parts.sh: {project}")

    if not str(job.get("name", "")).strip():
        errors.append("Не задано название запуска.")

    if not job.get("game"):
        errors.append("Не выбраны файлы игры.")

    if not job.get("cam"):
        errors.append("Не выбраны файлы вебки.")

    for path in list(job.get("game", [])) + list(job.get("cam", [])):
        if not Path(path).is_file():
            errors.append(f"Файл не найден: {path}")

    try:
        if int(job["top_h"]) + int(job["cam_h"]) != 1920:
            errors.append("Высота верхней и нижней зон TikTok должна давать 1920.")

        if int(job["top_h"]) % 2 or int(job["cam_h"]) % 2:
            errors.append("Высоты зон TikTok должны быть чётными числами.")

        if int(job["tiktok_min"]) > int(job["tiktok_max"]):
            errors.append("Минимум TikTok больше максимума.")

        if float(job["minutes"]) <= 0:
            errors.append("Длина хайлайтов должна быть больше нуля.")
    except (KeyError, TypeError, ValueError):
        errors.append("Некорректные числовые параметры.")

    return errors


def job_env(job, project, settings):
    tmin = int(job["tiktok_min"])
    tmax = int(job["tiktok_max"])
    count = min(tmax, max(tmin, math.ceil((tmin + tmax) / 2)))

    env = {
        "GAMEPLAY_PARTS": "|".join(to_bash_path(p, project) for p in job["game"]),
        "WEBCAM_PARTS": "|".join(to_bash_path(p, project) for p in job["cam"]),
        "RUN_NAME": sanitize_name(job["name"]),
        "HIGHLIGHT_MINUTES": str(job["minutes"]),
        "HIGHLIGHT_TOLERANCE_MIN": str(job["tolerance"]),
        "TIKTOK_COUNT": str(count),
        "TIKTOK_MIN_COUNT": str(tmin),
        "TIKTOK_MAX_COUNT": str(tmax),
        "TOP_H": str(job["top_h"]),
        "CAM_H": str(job["cam_h"]),
        "PIP_CORNER": str(job["pip_corner"]),
        "GAME_FILL": str(job["game_fill"]),
        "WHISPER_MODEL": str(job["whisper_model"]),
        "ENCODER": str(job["encoder"]),
        "GAME_VOLUME": str(job["game_volume"]),
        "MIC_VOLUME": str(job["mic_volume"]),
        "WATERMARK_TEXT": str(job.get("watermark", "")),
        "PROJECT_ONLY": "1" if job["mode"] == MODE_PROJECT else "0",
        "PYTHONUNBUFFERED": "1",
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    }

    if settings.get("venv_activate"):
        env["WHISPERX_VENV_ACTIVATE"] = settings["venv_activate"]

    if IS_WINDOWS:
        env["CHERE_INVOKING"] = "1"        # не уходить в домашнюю папку
        env["MSYS2_PATH_TYPE"] = "inherit"  # видеть python и ffmpeg из Windows PATH

    return env


def kill_process_tree(proc):
    if proc is None or proc.poll() is not None:
        return

    if IS_WINDOWS:
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        proc.terminate()


def iter_output_lines(stream):
    """Строки вывода, включая «живые» строки ffmpeg, которые идут через \\r."""

    buffer = b""

    while True:
        chunk = stream.read1(65536) if hasattr(stream, "read1") else stream.read(1)

        if not chunk:
            break

        buffer += chunk
        parts = re.split(rb"[\r\n]+", buffer)
        buffer = parts.pop()

        for part in parts:
            if part:
                yield part.decode("utf-8", errors="replace")

    if buffer:
        yield buffer.decode("utf-8", errors="replace")


def run_job(job, project, settings, emit, state):
    """Запускает одно задание. Возвращает код завершения."""

    errors = validate_job(job, project)

    if errors:
        for error in errors:
            emit(f"ОШИБКА: {error}")
        return 2

    bash = find_bash(settings.get("bash", ""))

    if not bash:
        emit("ОШИБКА: не найден Git Bash (bash.exe). Установите Git for Windows "
             "или укажите путь к bash.exe в настройках.")
        return 3

    env = os.environ.copy()
    env.update(job_env(job, project, settings))

    command = [bash] + (["--login"] if IS_WINDOWS else []) + ["scripts/run_pipeline_parts.sh"]

    work = Path(project) / "work"
    work.mkdir(exist_ok=True)
    log_path = work / f"app_{env['RUN_NAME']}.log"

    emit(f"=== Задание: {job['name']} "
         f"({'только проекты Resolve' if job['mode'] == MODE_PROJECT else 'полный рендер'}) ===")
    emit(f"Игра:  {env['GAMEPLAY_PARTS']}")
    emit(f"Вебка: {env['WEBCAM_PARTS']}")
    emit(f"Журнал: {log_path}")

    kwargs = {}

    if IS_WINDOWS:
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    try:
        proc = subprocess.Popen(
            command, cwd=project, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs,
        )
    except OSError as error:
        emit(f"ОШИБКА запуска: {error}")
        return 4

    state["proc"] = proc

    with log_path.open("w", encoding="utf-8") as log:
        for line in iter_output_lines(proc.stdout):
            emit(line)

            if not FFMPEG_STATS_RE.match(line):
                log.write(line + "\n")
                log.flush()

    code = proc.wait()
    state["proc"] = None

    emit(f"=== {job['name']}: {'готово' if code == 0 else f'ошибка, код {code}'} ===")

    return code


def result_dir(job, project):
    return Path(project) / "out" / sanitize_name(job["name"])


# ---------------------------------------------------------
# Окно
# ---------------------------------------------------------

def run_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    settings = load_settings()

    root = tk.Tk()
    root.title(APP_TITLE)
    root.geometry("980x860")
    root.minsize(900, 760)

    log_queue = queue.Queue()
    state = {"proc": None, "running": False, "stop": False, "last_dir": None}

    v_project = tk.StringVar(value=settings["project"])
    v_name = tk.StringVar(value=settings["job"].get("name", ""))
    v_mode = tk.StringVar(value=settings["job"].get("mode", MODE_PROJECT))

    def num_var(key, kind=int):
        value = settings["job"].get(key, DEFAULT_JOB[key])

        try:
            value = int(round(float(value))) if kind is int else float(value)
        except (TypeError, ValueError):
            value = DEFAULT_JOB[key]

        return (tk.IntVar if kind is int else tk.DoubleVar)(value=value)

    v_minutes = num_var("minutes")
    v_tol = num_var("tolerance")
    v_tmin = num_var("tiktok_min")
    v_tmax = num_var("tiktok_max")
    v_top = num_var("top_h")
    v_cam = num_var("cam_h")
    v_gvol = num_var("game_volume", float)
    v_mvol = num_var("mic_volume", float)
    v_corner = tk.StringVar(value=settings["job"].get("pip_corner", "br"))
    v_fill = tk.StringVar(value=settings["job"].get("game_fill", "blur"))
    v_model = tk.StringVar(value=settings["job"].get("whisper_model", "small"))
    v_enc = tk.StringVar(value=settings["job"].get("encoder", "libx264"))
    v_wm = tk.StringVar(value=settings["job"].get("watermark", DEFAULT_JOB["watermark"]))
    v_status = tk.StringVar(value="Готов к работе")
    v_stage = tk.StringVar(value="")

    game_files = list(settings["job"].get("game", []))
    cam_files = list(settings["job"].get("cam", []))
    queue_jobs = list(settings["queue"])

    pad = {"padx": 8, "pady": 4}

    # ---------- Папка проекта ----------
    frame_project = ttk.LabelFrame(root, text="Папка проекта (где лежит папка scripts)")
    frame_project.pack(fill="x", **pad)

    ttk.Entry(frame_project, textvariable=v_project).pack(side="left", fill="x", expand=True, padx=6, pady=6)

    def browse_project():
        folder = filedialog.askdirectory(initialdir=v_project.get() or None,
                                         title="Папка проекта")
        if folder:
            v_project.set(os.path.normpath(folder))

    ttk.Button(frame_project, text="Обзор…", command=browse_project).pack(side="left", padx=6)

    # ---------- Записи ----------
    frame_files = ttk.LabelFrame(
        root, text="Записи (если запись разбита на части, добавляйте файлы по порядку)")
    frame_files.pack(fill="x", **pad)

    row_name = ttk.Frame(frame_files)
    row_name.pack(fill="x", padx=6, pady=4)
    ttk.Label(row_name, text="Название запуска:").pack(side="left")
    ttk.Entry(row_name, textvariable=v_name, width=32).pack(side="left", padx=6)
    ttk.Label(row_name, text="(по нему называются папки analysis, work и out)").pack(side="left")

    def make_file_list(parent, title, store, on_add=None):
        box = ttk.Frame(parent)
        box.pack(side="left", fill="both", expand=True, padx=6, pady=4)
        ttk.Label(box, text=title).pack(anchor="w")

        listbox = tk.Listbox(box, height=4, exportselection=False)
        listbox.pack(fill="x")

        for path in store:
            listbox.insert("end", path)

        buttons = ttk.Frame(box)
        buttons.pack(fill="x", pady=2)

        def add():
            initial = os.path.dirname(store[-1]) if store else (v_project.get() or None)
            paths = filedialog.askopenfilenames(
                initialdir=initial, title=title,
                filetypes=[("Видео", "*.mkv *.mp4 *.mov *.avi"), ("Все файлы", "*.*")])

            for path in paths:
                path = os.path.normpath(path)
                store.append(path)
                listbox.insert("end", path)

            if paths and on_add:
                on_add(paths)

        def remove():
            for index in reversed(listbox.curselection()):
                listbox.delete(index)
                del store[index]

        def move(delta):
            selection = listbox.curselection()

            if not selection:
                return

            i = selection[0]
            j = i + delta

            if not 0 <= j < len(store):
                return

            store[i], store[j] = store[j], store[i]
            listbox.delete(0, "end")

            for path in store:
                listbox.insert("end", path)

            listbox.selection_set(j)

        ttk.Button(buttons, text="Добавить…", command=add).pack(side="left")
        ttk.Button(buttons, text="Убрать", command=remove).pack(side="left", padx=4)
        ttk.Button(buttons, text="↑", width=3, command=lambda: move(-1)).pack(side="left")
        ttk.Button(buttons, text="↓", width=3, command=lambda: move(1)).pack(side="left", padx=2)

        def refill():
            listbox.delete(0, "end")

            for path in store:
                listbox.insert("end", path)

        return refill

    files_row = ttk.Frame(frame_files)
    files_row.pack(fill="x")

    refill_holder = {}

    def guess_cam(paths):
        """Подсказывает файл вебки по имени файла игры: game_4 -> webc_4 / webcam_4."""

        if cam_files:
            return

        first = Path(paths[0])
        stem = first.stem

        for old in ("game", "gameplay", "Game"):
            if old in stem:
                for new in ("webc", "webcam", "cam"):
                    candidate = first.with_name(stem.replace(old, new) + first.suffix)

                    if candidate.is_file():
                        cam_files.append(os.path.normpath(str(candidate)))
                        refill_holder["cam"]()

                        if not v_name.get().strip():
                            v_name.set(sanitize_name(stem))

                        return

        if not v_name.get().strip():
            v_name.set(sanitize_name(stem))

    refill_holder["game"] = make_file_list(files_row, "Игра (видео + звук игры):", game_files, guess_cam)
    refill_holder["cam"] = make_file_list(files_row, "Вебка (видео + микрофон):", cam_files)

    # ---------- Режим ----------
    frame_mode = ttk.LabelFrame(root, text="Что сделать")
    frame_mode.pack(fill="x", **pad)

    ttk.Radiobutton(
        frame_mode, variable=v_mode, value=MODE_PROJECT,
        text="Только проекты для DaVinci Resolve (без рендера видео)",
    ).pack(anchor="w", padx=8, pady=2)
    ttk.Radiobutton(
        frame_mode, variable=v_mode, value=MODE_RENDER,
        text="Полный рендер: хайлайты, TikTok, субтитры для CapCut и проекты Resolve",
    ).pack(anchor="w", padx=8, pady=2)

    # ---------- Параметры ----------
    frame_params = ttk.LabelFrame(root, text="Параметры")
    frame_params.pack(fill="x", **pad)

    def spin(row, column, label, var, low, high, step=1, width=7):
        ttk.Label(frame_params, text=label).grid(row=row, column=column * 2, sticky="e", padx=4, pady=3)
        widget = ttk.Spinbox(frame_params, textvariable=var, from_=low, to=high,
                             increment=step, width=width)
        widget.grid(row=row, column=column * 2 + 1, sticky="w", padx=4, pady=3)

    def combo(row, column, label, var, values, width=9):
        ttk.Label(frame_params, text=label).grid(row=row, column=column * 2, sticky="e", padx=4, pady=3)
        widget = ttk.Combobox(frame_params, textvariable=var, values=values,
                              width=width, state="readonly")
        widget.grid(row=row, column=column * 2 + 1, sticky="w", padx=4, pady=3)

    spin(0, 0, "Хайлайты, мин:", v_minutes, 1, 120)
    spin(0, 1, "Допуск ± мин:", v_tol, 0, 30)
    spin(0, 2, "TikTok от:", v_tmin, 1, 30)
    spin(0, 3, "до:", v_tmax, 1, 30)

    spin(1, 0, "Верх (игра), px:", v_top, 400, 1500, 2)
    spin(1, 1, "Низ (вебка), px:", v_cam, 400, 1500, 2)
    combo(1, 2, "Фон игры:", v_fill, ["blur", "cover", "fit"])
    combo(1, 3, "Вебка в ролике:", v_corner, ["br", "bl", "tr", "tl"], 6)

    spin(2, 0, "Громкость игры:", v_gvol, 0.0, 2.0, 0.1)
    spin(2, 1, "Громкость микрофона:", v_mvol, 0.0, 2.0, 0.1)
    combo(2, 2, "Модель Whisper:", v_model, ["small", "medium", "large-v3"])
    combo(2, 3, "Кодировщик:", v_enc, ["libx264", "h264_nvenc"], 11)

    ttk.Label(frame_params, text="Вотермарка в проектах Resolve:").grid(
        row=3, column=0, columnspan=2, sticky="e", padx=4, pady=3)
    ttk.Entry(frame_params, textvariable=v_wm, width=22).grid(
        row=3, column=2, columnspan=2, sticky="w", padx=4, pady=3)
    ttk.Label(frame_params, foreground="gray", text="(пусто: без вотермарки)").grid(
        row=3, column=4, columnspan=3, sticky="w", padx=4)

    ttk.Label(
        frame_params, foreground="gray",
        text="Верх + низ должны давать 1920, оба числа чётные. Вебка в ролике: br — справа внизу, "
             "bl — слева внизу, tr — справа вверху, tl — слева вверху.",
    ).grid(row=4, column=0, columnspan=8, sticky="w", padx=6, pady=2)

    # ---------- Очередь ----------
    frame_queue = ttk.LabelFrame(root, text="Очередь заданий")
    frame_queue.pack(fill="x", **pad)

    tree = ttk.Treeview(frame_queue, columns=("name", "mode", "files"), show="headings", height=3)
    tree.heading("name", text="Название")
    tree.heading("mode", text="Режим")
    tree.heading("files", text="Файлы игры")
    tree.column("name", width=170)
    tree.column("mode", width=190)
    tree.column("files", width=520)
    tree.pack(fill="x", padx=6, pady=4)

    def mode_text(job):
        return "только проекты Resolve" if job["mode"] == MODE_PROJECT else "полный рендер"

    def refresh_tree():
        tree.delete(*tree.get_children())

        for job in queue_jobs:
            tree.insert("", "end", values=(
                job["name"], mode_text(job),
                ", ".join(os.path.basename(p) for p in job["game"])))

    refresh_tree()

    # ---------- Сбор формы ----------
    def form_job():
        return {
            "name": v_name.get().strip(),
            "game": list(game_files),
            "cam": list(cam_files),
            "mode": v_mode.get(),
            "minutes": float(v_minutes.get()),
            "tolerance": float(v_tol.get()),
            "tiktok_min": int(v_tmin.get()),
            "tiktok_max": int(v_tmax.get()),
            "top_h": int(v_top.get()),
            "cam_h": int(v_cam.get()),
            "pip_corner": v_corner.get(),
            "game_fill": v_fill.get(),
            "whisper_model": v_model.get(),
            "encoder": v_enc.get(),
            "game_volume": float(v_gvol.get()),
            "mic_volume": float(v_mvol.get()),
            "watermark": v_wm.get().strip(),
        }

    def persist():
        try:
            settings["job"] = form_job()
        except (tk.TclError, ValueError):
            pass

        settings["project"] = v_project.get()
        settings["queue"] = queue_jobs
        save_settings(settings)

    def add_to_queue():
        try:
            job = form_job()
        except (tk.TclError, ValueError):
            messagebox.showerror(APP_TITLE, "Проверьте числовые поля.")
            return

        errors = validate_job(job, v_project.get())

        if errors:
            messagebox.showerror(APP_TITLE, "\n".join(errors))
            return

        queue_jobs.append(job)
        refresh_tree()
        persist()

        # Форма очищается под следующий стрим, параметры остаются.
        game_files.clear()
        cam_files.clear()
        refill_holder["game"]()
        refill_holder["cam"]()
        v_name.set("")

    def remove_from_queue():
        for item in tree.selection():
            del queue_jobs[tree.index(item)]

        refresh_tree()
        persist()

    queue_buttons = ttk.Frame(frame_queue)
    queue_buttons.pack(fill="x", padx=6, pady=2)
    ttk.Button(queue_buttons, text="Добавить задание в очередь", command=add_to_queue).pack(side="left")
    ttk.Button(queue_buttons, text="Убрать выбранное", command=remove_from_queue).pack(side="left", padx=6)

    # ---------- Запуск ----------
    frame_run = ttk.Frame(root)
    frame_run.pack(fill="x", **pad)

    button_start = ttk.Button(frame_run, text="▶ Запустить")
    button_stop = ttk.Button(frame_run, text="■ Остановить", state="disabled")
    button_open = ttk.Button(frame_run, text="Открыть папку результата", state="disabled")

    button_start.pack(side="left")
    button_stop.pack(side="left", padx=6)
    button_open.pack(side="left")

    progress = ttk.Progressbar(root, maximum=100)
    progress.pack(fill="x", padx=8, pady=2)
    ttk.Label(root, textvariable=v_stage).pack(anchor="w", padx=8)
    ttk.Label(root, textvariable=v_status, foreground="gray").pack(anchor="w", padx=8)

    log_frame = ttk.Frame(root)
    log_frame.pack(fill="both", expand=True, padx=8, pady=4)

    log_text = tk.Text(log_frame, height=12, wrap="word", state="disabled",
                       background="#111", foreground="#ddd", insertbackground="#ddd")
    scroll = ttk.Scrollbar(log_frame, command=log_text.yview)
    log_text.configure(yscrollcommand=scroll.set)
    log_text.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")

    def append_log(line):
        log_text.configure(state="normal")
        log_text.insert("end", line + "\n")
        log_text.see("end")
        log_text.configure(state="disabled")

    def pump():
        try:
            while True:
                kind, payload = log_queue.get_nowait()

                if kind == "line":
                    stage = STAGE_RE.search(payload)

                    if stage:
                        number, total = int(stage.group(1)), int(stage.group(2))
                        progress["value"] = 100.0 * (number - 1) / max(total, 1)
                        v_stage.set(f"Этап {number} из {total}")

                    if FFMPEG_STATS_RE.match(payload):
                        v_status.set(payload.strip()[:140])
                    else:
                        append_log(payload)

                elif kind == "done":
                    state["running"] = False
                    button_start.configure(state="normal")
                    button_stop.configure(state="disabled")
                    v_status.set(payload)

                    if state["last_dir"] and Path(state["last_dir"]).exists():
                        button_open.configure(state="normal")
        except queue.Empty:
            pass

        root.after(150, pump)

    def worker(jobs, project):
        failed = 0

        for job in jobs:
            if state["stop"]:
                break

            code = run_job(job, project, settings,
                           lambda line: log_queue.put(("line", line)), state)

            state["last_dir"] = str(result_dir(job, project))

            if code != 0:
                failed += 1

                if state["stop"]:
                    break

        if state["stop"]:
            message = "Остановлено."
        elif failed:
            message = f"Завершено с ошибками: {failed} из {len(jobs)}. Журнал в папке work."
        else:
            message = "Готово. Результаты в папке out."

        log_queue.put(("done", message))

    def start():
        if state["running"]:
            return

        project = v_project.get().strip()
        jobs = [dict(j) for j in queue_jobs]

        if not jobs:
            try:
                job = form_job()
            except (tk.TclError, ValueError):
                messagebox.showerror(APP_TITLE, "Проверьте числовые поля.")
                return

            errors = validate_job(job, project)

            if errors:
                messagebox.showerror(APP_TITLE, "\n".join(errors))
                return

            jobs = [job]

        persist()

        state.update(running=True, stop=False)
        progress["value"] = 0
        v_stage.set("")
        button_start.configure(state="disabled")
        button_stop.configure(state="normal")
        button_open.configure(state="disabled")

        threading.Thread(target=worker, args=(jobs, project), daemon=True).start()

    def stop():
        if not state["running"]:
            return

        state["stop"] = True
        kill_process_tree(state.get("proc"))
        v_status.set("Останавливаю…")

    def open_result():
        folder = state.get("last_dir")

        if folder and Path(folder).exists():
            if IS_WINDOWS:
                os.startfile(folder)  # noqa: S606
            else:
                subprocess.Popen(["xdg-open", folder])

    button_start.configure(command=start)
    button_stop.configure(command=stop)
    button_open.configure(command=open_result)

    def on_close():
        if state["running"]:
            if not messagebox.askyesno(APP_TITLE, "Обработка идёт. Остановить и выйти?"):
                return

            state["stop"] = True
            kill_process_tree(state.get("proc"))

        persist()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)

    bash = find_bash(settings.get("bash", ""))

    if not bash:
        append_log("ВНИМАНИЕ: Git Bash не найден. Установите Git for Windows "
                   "(https://git-scm.com), без него запуск невозможен.")
    else:
        append_log(f"Git Bash: {bash}")

    root.after(150, pump)
    root.mainloop()


# ---------------------------------------------------------
# Запуск без окна
# ---------------------------------------------------------

def run_headless(project, jobs_file):
    settings = load_settings()
    data = json.loads(Path(jobs_file).read_text(encoding="utf-8-sig"))
    jobs = data if isinstance(data, list) else [data]

    state = {"proc": None}
    exit_code = 0

    for raw in jobs:
        job = dict(DEFAULT_JOB)
        job.update(raw)
        code = run_job(job, project, settings, print, state)
        exit_code = exit_code or code

    return exit_code


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run", help="JSON с заданиями: запуск без окна")
    parser.add_argument("--project", default="", help="папка проекта (для --run)")
    args = parser.parse_args()

    if args.run:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.exit(run_headless(args.project or default_project_dir(), args.run))

    run_gui()


if __name__ == "__main__":
    main()
