# Highlights Studio

**Автоматическая нарезка хайлайтов и TikTok из записей стримов.**
*Finds funny moments in a stream recording (by speech and mic loudness) and builds a highlights video, vertical TikTok/Shorts clips with subtitles, and DaVinci Resolve projects where you can fine-tune every cut.*

## Что умеет

- Находит яркие моменты по речи (смех, самоирония, удивление, реакции; расшифровка через [WhisperX](https://github.com/m-bain/whisperX)) и по всплескам громкости микрофона.
- Собирает **хайлайты нужной длины** (например 15 минут ± допуск): игра, вебка в углу, звук нормализован до −16 LUFS.
- Делает **5–10 вертикальных роликов 1080×1920** (геймплей сверху, вебка снизу) с громкостью −14 LUFS.
- Создаёт **субтитры SRT** для CapCut: для ролика и для каждого TikTok.
- Генерирует **проекты DaVinci Resolve** (FCPXML): все клипы на таймлайнах с запасом по краям, вотермарка, SRT под каждый таймлайн. Можно получить только проекты, без рендера видео.
- Окно для Windows с очередью заданий (или запуск из консоли и из файла заданий).

## Быстрый старт (Windows)

1. Установите Python 3.10+, [Git for Windows](https://git-scm.com), [ffmpeg](https://ffmpeg.org) (в PATH) и WhisperX в окружение `.venv`:
   ```
   python -m venv .venv
   .venv\Scripts\activate
   pip install numpy whisperx
   ```
2. Скопируйте `config.local.env.example` в `config.local.env` и впишите свои настройки (вотермарка и т.п.).
3. Запустите `Highlights_app.bat`, выберите файлы игры и вебки, режим и нажмите «Запустить».

То же из консоли (Git Bash):

```bash
GAMEPLAY_PARTS="game.mkv" WEBCAM_PARTS="webc.mkv" \
HIGHLIGHT_MINUTES=15 PROJECT_ONLY=1 \
bash scripts/run_pipeline_parts.sh 2>&1 | tee work/pipeline.log
```

`PROJECT_ONLY=1` создаёт только проекты Resolve и таблицу кандидатов, `PROJECT_ONLY=0` (по умолчанию) делает ещё и готовые видео.

## Что нужно на входе

Две записи одного стрима, записанные синхронно: **игра** (картинка и звук игры) и **вебка** (картинка и звук микрофона). Каждая может состоять из нескольких файлов подряд (`game_1.mkv`, `game_2.mkv`).

## Документация

Полная инструкция, все настройки и описание каждого файла проекта: [`INSTRUCTIONS.txt`](INSTRUCTIONS.txt).
Известные ограничения: [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md). Итоги код-ревью: [`docs/CODE_REVIEW.md`](docs/CODE_REVIEW.md).

## Устройство

```
scripts/
  run_pipeline_parts.sh        главный конвейер (10 этапов)
  highlight_app.pyw            окно приложения
  probe_parts.py, source_map.py   проверка и сопоставление файлов-кусков
  analyze_audio.py             анализ громкости микрофона
  find_candidates.py           поиск моментов по тексту и звуку
  select_auto_candidates.py    выбор лучших до нужной длины
  expand_selected_candidates.py, pick_tiktoks.py
  subtitles.py                 субтитры SRT
  render_clips.py              нарезка и рендер (ffmpeg)
  make_resolve_project.py      проекты DaVinci Resolve
  normalize_loudness.sh        нормализация громкости
tests/                         unittest, в том числе сквозные тесты на синтетических видео
```

## Тесты

```
pip install numpy
python -m unittest discover -s tests -v
```

Нужен `ffmpeg`; без него интеграционные тесты пропускаются. Расшифровка WhisperX в тестах не запускается.

## Лицензия

MIT, см. [`LICENSE`](LICENSE).
