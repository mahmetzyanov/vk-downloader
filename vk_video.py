# /// script
# requires-python = ">=3.10"
# dependencies = ["yt-dlp", "truststore>=0.10.1; sys_platform == 'win32'"]
# ///
# Запуск: uv run vk_video.py
# Проверка зависимостей без открытия окна: uv run vk_video.py --check

"""Загрузка одного открытого ролика VK или RUTUBE. Python 3.10+, Tkinter, yt-dlp, FFmpeg."""
import argparse
import json
import logging
import re
import time
import webbrowser
from http.client import HTTPException
from urllib.request import Request, urlopen
import os
import sqlite3
import subprocess
import sys
import tempfile
import shutil
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
try:
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    Frame = ttk.Frame
except ImportError:
    # Терминальный режим не требует пакета python3-tk.
    tk = None
    Frame = object
from urllib.parse import urlsplit

# Подключаем Windows CryptoAPI до импорта сетевых модулей yt-dlp.
# При импорте приложения из других программ не меняем глобальный SSL-контекст.
if __name__ == '__main__' and sys.platform == 'win32':
    # Перенаправление в файл или CI может использовать кодировку без кириллицы.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    if sys.getwindowsversion().major < 10:
        sys.exit('Для запуска требуется Windows 10 или новее.')
    if sys.version_info < (3, 11):
        sys.exit('Для Windows установите Python 3.11 или новее.')
    import truststore
    truststore.inject_into_ssl()

from yt_dlp import YoutubeDL
from yt_dlp.extractor.rutube import RutubeIE
from yt_dlp.extractor.vk import VKIE

OPTIONS = dict(quiet=True, noprogress=True, no_warnings=True, noplaylist=True, socket_timeout=20,
               retries=2, fragment_retries=2, nocolor=True)
if sys.platform == 'win32':
    OPTIONS['compat_opts'] = {'no-certifi'}


def error_message(exc):
    message = str(exc)
    if 'CERTIFICATE_VERIFY_FAILED' in message or 'CERT_TRUST_' in message:
        return ('Не удалось проверить HTTPS-сертификат сервера. Проверьте дату и время '
                'и откройте ролик в браузере. Если в сети используется HTTPS-прокси, '
                'обратитесь к администратору.')
    return message


def validate(url):
    parts = urlsplit(url)
    if parts.hostname == 'rutube.ru':
        video_id = parts.path.removeprefix('/video/').removesuffix('/')
        if parts.path.startswith('/video/') and len(video_id) == 32 and RutubeIE.suitable(url):
            return
    elif parts.hostname in ('vk.ru', 'vk.com', 'vkvideo.ru', 'm.vk.ru', 'm.vk.com', 'm.vkvideo.ru'):
        if VKIE.suitable(url):
            return
    raise ValueError('Вставьте прямую ссылку на ролик с vk.com, vk.ru, vkvideo.ru или rutube.ru.')


def silent_rutube(url, formats):
    return (urlsplit(url).hostname == 'rutube.ru' and bool(formats)
            and all(f.get('acodec') == 'none' for f in formats))


def inspect_video(url):
    validate(url)
    with YoutubeDL(OPTIONS) as ydl:
        info = ydl.extract_info(url, download=False)
    formats = info.get('formats') or [info]
    audio = any(f.get('vcodec') == 'none' and f.get('acodec') != 'none'
                for f in formats)
    silent = silent_rutube(url, formats)
    heights = sorted({int(f['height']) for f in formats if f.get('height')
                      and f.get('vcodec') != 'none' and not f.get('has_drm')
                      and (silent or audio or f.get('acodec') != 'none')}, reverse=True)
    if not heights or info.get('is_live'):
        raise ValueError('Нет доступных разрешений для скачивания этого ролика.')
    return info.get('title') or 'Видео', heights


@dataclass(frozen=True)
class Progress:
    stage: str
    percent: float | None = None
    details: str = ''


def stream_name(info):
    if info.get('vcodec') == 'none':
        return 'Аудио'
    if info.get('acodec') == 'none':
        return 'Видео'
    return 'Видео со звуком'


def format_eta(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    prefix = f'{hours}:' if hours else ''
    return f'{prefix}{minutes:02d}:{seconds:02d}'


def format_size(size):
    if size < 1000:
        return f'{size} Б'
    if size < 1_000_000:
        return f'{size / 1000:.1f} КБ'
    return f'{size / 1_000_000:.1f} МБ'


def download_progress(data):
    stage = stream_name(data.get('info_dict') or {})
    done = data.get('downloaded_bytes') or 0
    exact = data.get('total_bytes')
    size = exact or data.get('total_bytes_estimate')
    volume = format_size(done)
    percent = None
    if size and size > 0:
        percent = min(100, 100 * done / size)
        approx = '' if exact else '≈'
        stage += f' · {approx}{int(percent)}%'
        volume += f' из {approx}{format_size(size)}'
    details = [volume]
    speed = data.get('speed')
    if speed and speed > 0:
        details.append(f'{format_size(round(speed))}/с')
    eta = data.get('eta')
    if eta is not None and eta >= 0:
        details.append(f'осталось {format_eta(eta)}')
    return Progress(stage, percent, ' · '.join(details))


class Cancelled(Exception):
    """Пользователь остановил загрузку."""


class PauseRequested(Exception):
    """Выйти из HTTP-загрузчика, чтобы он закрыл .part перед паузой."""


class DownloadControl:
    def __init__(self):
        self.running = threading.Event()
        self.running.set()
        self.cancelled = threading.Event()
        self.merging = threading.Event()
        self.completed = None

    def pause(self):
        if not self.cancelled.is_set():
            self.running.clear()

    def resume(self):
        self.running.set()

    def cancel(self):
        self.cancelled.set()
        self.running.set()

    def check(self):
        if self.cancelled.is_set():
            raise Cancelled()

    def wait(self, report, percent):
        self.check()
        report(Progress('На паузе', percent or 0))
        self.running.wait()
        self.check()
        report(Progress('Продолжение загрузки…'))


class ResumeLogger(logging.Logger):
    """yt-dlp сообщает об отказе Range через журнал, а не progress_hooks."""

    def __init__(self):
        super().__init__('vk-downloader')
        self.restarted = False

    def debug(self, msg, *args, **kwargs):
        if '[download] Unable to resume' in msg:
            self.restarted = True


def download(url, folder, height, report, control=None):
    control = control or DownloadControl()
    logger = ResumeLogger()
    last_percent = None
    retrying = False
    validate(url)
    if not folder.is_dir():
        raise ValueError('Выберите существующую папку.')
    if not shutil.which('ffmpeg'):
        raise ValueError('Установите FFmpeg для объединения видео и звука.')
    reserve = 100 * 1024**2

    def check_space(required=0):
        if shutil.disk_usage(folder).free < required + reserve:
            raise OSError('Недостаточно места. Освободите место или выберите другой диск.')

    def progress(data):
        nonlocal last_percent
        control.check()
        if data['status'] == 'downloading':
            check_space()
            update = download_progress(data)
            last_percent = update.percent
            if logger.restarted:
                update = Progress('Заново · ' + update.stage, update.percent, update.details)
            report(update)
            if not control.running.is_set():
                protocol = (data.get('info_dict') or {}).get('protocol')
                if protocol in ('http', 'https'):
                    raise PauseRequested()
                # Для фрагментированных потоков сохраняем состояние загрузчика.
                control.wait(report, last_percent)
            control.check()
        elif data['status'] == 'finished':
            report(Progress('Обработка файла…'))

    def postprocess(data):
        if data.get('postprocessor') == 'Merger' and data.get('status') == 'started':
            control.merging.set()
            control.check()
            report(Progress('FFmpeg · Объединение видео и звука…'))

    check_space()
    final_paths = []
    selector = f'bv[height={height}]+ba/b[height={height}]'
    if urlsplit(url).hostname == 'rutube.ru':
        selector += f'/bv[height={height}]'
    options = dict(OPTIONS, post_hooks=[final_paths.append], format=selector,
                   paths={'home': str(folder)}, overwrites=False,
                   continuedl=True, nopart=False, logger=logger,
                   outtmpl=f'%(title).100B [%(id)s] {height}p.%(ext)s',
                   progress_hooks=[progress], postprocessor_hooks=[postprocess])
    while True:
        control.check()
        try:
            with YoutubeDL(options) as ydl:
                info = ydl.extract_info(url, download=False)
                control.check()
                streams = info.get('requested_formats') or [info]
                if (len(streams) == 1 and streams[0].get('acodec') == 'none'
                        and urlsplit(url).hostname == 'rutube.ru'
                        and not silent_rutube(url, info.get('formats'))):
                    raise ValueError('Для выбранного разрешения недоступен звук. Обновите список разрешений.')
                size = sum(s.get('filesize') or s.get('filesize_approx') or 0 for s in streams)
                # При продолжении часть объёма уже учтена файловой системой.
                if retrying:
                    check_space()
                else:
                    check_space(size * (2 if len(streams) > 1 else 1))
                control.check()
                ydl.process_info(info)
            break
        except PauseRequested:
            retrying = True
            control.wait(report, last_percent)
    if final_paths and info.get('__real_download', True):
        path = Path(final_paths[-1]).absolute()
        if path.is_file():
            control.completed = HistoryEntry(info.get('title') or path.stem, url, height, path,
                                             path.stat().st_size, datetime.now().strftime('%d.%m.%Y %H:%M:%S'))
    if logger.restarted:
        return 'Готово. Сервер не поддержал докачку, поток скачан заново.'
    return 'Готово. Файл в выбранной папке. Существующие файлы сохранены.'


MIN_WIDTH, MIN_HEIGHT = 680, 540


def config_path():
    base = Path(os.environ.get('XDG_CONFIG_HOME', ''))
    if not base.is_absolute():
        base = Path.home() / '.config'
    return base / 'vk-downloader' / 'config.json'


def load_settings(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def save_settings(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False)
    temp_path = Path(tmp.name)
    try:
        with tmp:
            json.dump(data, tmp, indent=2)
            tmp.write('\n')
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def download_directory(saved):
    if isinstance(saved, str) and '\x00' not in saved:
        try:
            folder = Path(saved)
            if folder.is_absolute() and folder.is_dir() and os.access(folder, os.W_OK | os.X_OK):
                return folder
        except (OSError, UnicodeError):
            pass
    videos = Path.home() / 'Videos'
    return videos if videos.is_dir() else Path.home()


def window_geometry(saved, screen_width, screen_height):
    if not isinstance(saved, dict):
        return None
    w, h, x, y = (saved.get(key) for key in ('width', 'height', 'x', 'y'))
    if any(type(v) is not int for v in (w, h, x, y)) or w <= 0 or h <= 0:
        return None
    w = min(max(MIN_WIDTH, w), screen_width)
    h = min(max(MIN_HEIGHT, h), screen_height)
    x = max(0, min(x, screen_width - w))
    y = max(0, min(y, screen_height - h))
    return f'{w}x{h}+{x}+{y}'


def open_folder(folder):
    if not folder.is_dir():
        raise FileNotFoundError(f'Папка недоступна: {folder}')
    if sys.platform == 'win32':
        os.startfile(str(folder))
    else:
        opener = 'open' if sys.platform == 'darwin' else 'xdg-open'
        subprocess.run([opener, str(folder)], check=True)


@dataclass(eq=False)
class Job:
    url: str
    title: str
    folder: Path
    height: int
    state: str = 'Ожидает'
    error: str = ''

    def record(self):
        state = self.state if self.state in ('Ошибка', 'Отменено') else 'Ожидает'
        return dict(url=self.url, title=self.title, folder=str(self.folder),
                    height=self.height, state=state)


def load_jobs(path):
    items = load_settings(path).get('jobs')
    if not isinstance(items, list):
        return []
    jobs = []
    for item in items:
        try:
            url, title, folder, height = (item[k] for k in ('url', 'title', 'folder', 'height'))
            if not all(isinstance(v, str) and v and '\x00' not in v for v in (url, title, folder)):
                continue
            if type(height) is not int or not 0 < height <= 65535 or not Path(folder).is_absolute():
                continue
            validate(url)
            state = item.get('state')
            if state not in ('Ошибка', 'Отменено'):
                state = 'Ожидает'
            jobs.append(Job(url, title, Path(folder), height, state))
        except (ValueError, TypeError, KeyError):
            continue
    return jobs


def save_jobs(path, jobs):
    save_settings(path, {'jobs': [job.record() for job in jobs if job.state != 'Готово']})


@dataclass(frozen=True)
class HistoryEntry:
    title: str
    url: str
    height: int
    path: Path
    size: int
    saved: str
    key: int = 0


class History:
    """Каждая операция выполняется с отдельным подключением в рабочем потоке."""

    def __init__(self, path):
        self.path = path

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS downloads (
                id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
                url TEXT NOT NULL, height INTEGER NOT NULL, path TEXT NOT NULL,
                size INTEGER NOT NULL, saved TEXT NOT NULL)''')
            yield db

    def add(self, item):
        with self.connection() as db:
            db.execute('INSERT INTO downloads(title,url,height,path,size,saved) VALUES(?,?,?,?,?,?)',
                       (item.title, item.url, item.height, str(item.path), item.size, item.saved))

    def read(self):
        with self.connection() as db:
            rows = db.execute('SELECT title,url,height,path,size,saved,id FROM downloads ORDER BY id DESC')
            return [HistoryEntry(title, url, height, Path(path), size, saved, key)
                    for title, url, height, path, size, saved, key in rows]

    def remove(self, key):
        with self.connection() as db:
            db.execute('DELETE FROM downloads WHERE id=?', (key,))

    def clear(self):
        with self.connection() as db:
            db.execute('DELETE FROM downloads')


def play_video(path):
    if not path.is_absolute() or path.suffix.lower() not in {
            '.mp4', '.webm', '.mkv', '.mov', '.avi', '.flv', '.m4v', '.ts', '.mpeg', '.mpg', '.3gp'}:
        raise ValueError('Неизвестный формат видео. Откройте папку с файлом.')
    if not path.is_file():
        raise FileNotFoundError(f'Файл перемещён или удалён: {path}')
    if sys.platform == 'win32':
        os.startfile(str(path))
    else:
        subprocess.run(['open' if sys.platform == 'darwin' else 'xdg-open', str(path)], check=True)


class Readout(Frame):
    """Длинный текст можно прокрутить и скопировать, не меняя высоту окна."""

    def __init__(self, parent, variable):
        super().__init__(parent)
        self.text = tk.Text(self, height=2, width=1, wrap='word', font='TkDefaultFont',
                            borderwidth=0, highlightthickness=1, takefocus=True)
        scroll = ttk.Scrollbar(self, command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.text.pack(fill='both', expand=True)

        def update(*_):
            self.text.configure(state='normal')
            self.text.delete('1.0', 'end')
            self.text.insert('1.0', variable.get())
            self.text.yview_moveto(0)
            self.text.configure(state='disabled')

        trace = variable.trace_add('write', update)
        self.bind('<Destroy>', lambda _: variable.trace_remove('write', trace))
        update()


class HistoryTab(Frame):
    def __init__(self, notebook, owner):
        super().__init__(notebook, padding=18)
        self.owner = owner
        self.storage = History(owner.config.with_name('history.sqlite3'))
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.results = deque()
        self.entries = {}
        self.search = tk.StringVar()
        self.details = tk.StringVar()
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        ttk.Label(self, text='Поиск по названию').grid(row=0, sticky='w')
        self.search_entry = ttk.Entry(self, textvariable=self.search)
        self.search_entry.grid(row=1, sticky='ew', pady=(4, 12))
        self.search.trace_add('write', self.render)
        panel = ttk.Frame(self)
        panel.grid(row=2, sticky='nsew')
        self.table = ttk.Treeview(panel, columns=('title', 'date', 'height', 'size'),
                                  show='headings', selectmode='browse', height=6)
        scroll = ttk.Scrollbar(panel, command=self.table.yview)
        scroll.pack(side='right', fill='y')
        self.table.configure(yscrollcommand=scroll.set)
        self.table.pack(fill='both', expand=True)
        for col, name, width in [('title', 'Видео', 220), ('date', 'Дата и время', 155),
                                 ('height', 'Качество', 90), ('size', 'Размер', 110)]:
            self.table.heading(col, text=name)
            self.table.column(col, width=width, stretch=col == 'title')
        self.table.bind('<<TreeviewSelect>>', self.selection)
        self.table.bind('<Double-1>', lambda _: self.open_item())
        self.table.bind('<Return>', lambda _: self.open_item())
        self.path_view = Readout(self, self.details)
        self.path_view.grid(row=3, sticky='ew', pady=8)
        self.link = tk.StringVar()
        ttk.Entry(self, textvariable=self.link, state='readonly').grid(row=4, sticky='ew')
        actions = ttk.Frame(self)
        actions.grid(row=5, sticky='ew', pady=(12, 8))
        self.buttons = []
        for label, command in [('Открыть видео', self.open_item),
                               ('Открыть папку', lambda: self.open_item(folder=True)),
                               ('Скачать снова', self.repeat)]:
            button = ttk.Button(actions, text=label, command=command)
            button.pack(side='left', padx=(0, 6))
            self.buttons.append(button)
        remove = ttk.Button(actions, text='Удалить запись', command=self.remove)
        remove.pack(side='right')
        self.buttons.append(remove)
        self.clear_button = ttk.Button(self, text='Очистить историю', command=self.clear)
        self.clear_button.grid(row=6, sticky='e')
        self.render()
        if self.storage.path.exists():
            self.submit()

    def submit(self, operation=None, *args, refresh=True):
        def worker():
            try:
                if operation:
                    operation(*args)
                if refresh:
                    self.results.append(('rows', self.storage.read()))
            except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
                self.results.append(('error', str(exc)))
        self.pool.submit(worker)

    def poll(self):
        while self.results:
            kind, value = self.results.popleft()
            if kind == 'error':
                messagebox.showwarning('История', value)
            else:
                self.entries = {str(item.key): item for item in value}
                self.render()

    def selected(self):
        keys = self.table.selection()
        return self.entries.get(keys[0]) if keys else None

    def render(self, *_):
        previous = self.table.selection()
        self.table.delete(*self.table.get_children())
        term = self.search.get().strip().casefold()
        for key, item in self.entries.items():
            if term in item.title.casefold():
                self.table.insert('', 'end', iid=key, values=(
                    item.title, item.saved, f'{item.height}p', format_size(item.size)))
        if previous and self.table.exists(previous[0]):
            self.table.selection_set(previous[0])
        self.clear_button.configure(state='normal' if self.entries else 'disabled')
        self.selection()

    def selection(self, *_):
        item = self.selected()
        for button in self.buttons:
            button.configure(state='normal' if item else 'disabled')
        self.link.set(item.url if item else '')
        self.details.set(str(item.path) if item else f'Записей в списке — {len(self.table.get_children())}')

    def open_item(self, folder=False):
        item = self.selected()
        if item:
            if folder:
                self.submit(open_folder, item.path.parent, refresh=False)
            else:
                self.submit(play_video, item.path, refresh=False)

    def repeat(self):
        item = self.selected()
        if not item:
            return
        if self.owner.busy:
            messagebox.showinfo('История', 'Дождитесь завершения активной операции.')
            return
        self.master.select(self.owner.download_tab)
        self.owner.path.set(str(download_directory(str(item.path.parent))))
        self.owner.url.set(item.url)
        self.owner.requested_height = item.height
        self.owner.lookup()

    def remove(self):
        item = self.selected()
        if item and messagebox.askyesno('История', 'Удалить запись из истории? Видео останется на диске.'):
            self.submit(self.storage.remove, item.key)

    def clear(self):
        if messagebox.askyesno('История', 'Удалить всю историю, включая скрытые поиском записи? '
                               'Видеофайлы останутся на диске.'):
            self.submit(self.storage.clear)


VERSION = '1.2.1'
REPOSITORY = 'mahmetzyanov/vk-downloader'
RELEASES = f'https://github.com/{REPOSITORY}/releases'
LATEST = f'https://api.github.com/repos/{REPOSITORY}/releases/latest'


def stable_version(tag):
    if not isinstance(tag, str) or not re.fullmatch(r'v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}', tag):
        raise ValueError('Неверный номер выпуска')
    return tuple(map(int, tag[1:].split('.')))


def update_available(tag):
    current, _, suffix = VERSION.partition('-')
    installed = stable_version('v' + current)
    latest = stable_version(tag)
    return latest > installed or (latest == installed and bool(suffix))


def check_updates():
    request = Request(LATEST, headers={'User-Agent': f'VK-Downloader/{VERSION}',
                                       'Accept': 'application/vnd.github+json'})
    try:
        with urlopen(request, timeout=8) as response:
            data = json.loads(response.read(256 * 1024))
        if not isinstance(data, dict) or data.get('draft') or data.get('prerelease'):
            raise ValueError
        tag = data.get('tag_name')
        stable_version(tag)
        return tag
    except (OSError, HTTPException, ValueError, RecursionError) as exc:
        raise ValueError('Не удалось проверить обновления. Проверьте подключение к GitHub '
                         'или повторите попытку позже.') from exc


def update_message(tag):
    if update_available(tag):
        return f'Доступна новая версия {tag}.'
    return f'Новых версий нет. Последний стабильный выпуск — {tag}.'


class UpdatesTab(Frame):
    def __init__(self, notebook, settings):
        super().__init__(notebook, padding=20)
        self.notebook = notebook
        self.columnconfigure(0, weight=1)
        self.results = deque()
        self.auto = tk.BooleanVar(value=settings.get('auto_updates') is True)
        self.last = settings.get('update_checked_at')
        self.tag = settings.get('update_tag')
        self.message = tk.StringVar(value='Проверка ещё не выполнялась.')
        ttk.Label(self, text=f'VK Downloader  ·  v{VERSION}').grid(sticky='w')
        ttk.Label(self, textvariable=self.message, wraplength=530).grid(sticky='w', pady=14)
        self.button = ttk.Button(self, text='Проверить сейчас', command=self.start)
        self.button.grid(sticky='w')
        ttk.Button(self, text='Открыть выпуски на GitHub', command=self.open_release).grid(
            sticky='w', pady=10)
        ttk.Checkbutton(self, variable=self.auto, command=self.maybe_start,
                        text='Проверять при запуске не чаще раза в сутки').grid(sticky='w', pady=8)
        ttk.Label(self, wraplength=520, text='Приложение запрашивает номер версии на GitHub. '
                  'Ссылки на видео и история не передаются. Скачивание и установка вручную.').grid(sticky='w')

    def maybe_start(self):
        if not self.auto.get():
            return
        try:
            stable_version(self.tag)
            if type(self.last) is int and time.time() - 86400 < self.last <= time.time():
                self.render()
                return
        except ValueError:
            pass
        self.start()

    def start(self):
        if self.button.instate(['disabled']):
            return
        self.button.configure(state='disabled')
        self.message.set('Проверяю выпуски на GitHub…')
        results = self.results

        def worker():
            try:
                results.append((check_updates(), None))
            except ValueError as exc:
                results.append((None, str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        if not self.results:
            return
        tag, error = self.results.popleft()
        self.button.configure(state='normal')
        if error:
            self.message.set(error)
            return
        self.tag, self.last = tag, int(time.time())
        self.render()

    def render(self):
        stamp = datetime.fromtimestamp(self.last).strftime('%d.%m.%Y %H:%M')
        self.message.set(f'{update_message(self.tag)}\nПроверено {stamp}')
        label = f'Обновления · {self.tag}' if update_available(self.tag) else 'Обновления'
        self.notebook.tab(self, text=f' {label} ')

    def open_release(self):
        url = RELEASES
        try:
            stable_version(self.tag)
            url += '/tag/' + self.tag
        except ValueError:
            pass
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()


class Window:
    def __init__(self, root, minimal=False):
        self.minimal = minimal
        self.root = root
        root.title('Видео VK и RUTUBE')
        root.minsize(520 if minimal else MIN_WIDTH, 370 if minimal else MIN_HEIGHT)
        self.config = config_path()
        settings = load_settings(self.config)
        self.requested_height = None
        self.preferred = settings.get('preferred_resolution')
        if type(self.preferred) is not int or not 0 < self.preferred <= 65535:
            self.preferred = None
        geometry = window_geometry(settings.get('window'), root.winfo_screenwidth(),
                                   root.winfo_screenheight())
        if geometry and not minimal:
            root.geometry(geometry)
        self.queue_path = self.config.with_name('queue.json')
        self.jobs = [] if minimal else load_jobs(self.queue_path)
        self.active = None
        root.rowconfigure(0, weight=1)
        root.columnconfigure(0, weight=1)
        self.tabs = ttk.Notebook(root)
        self.tabs.grid(sticky='nsew')
        self.download_tab = box = ttk.Frame(self.tabs, padding=(19, 8, 19, 19))
        self.tabs.add(box, text=' Загрузки ')
        self.updates = None
        self.history = None
        if not minimal:
            self.history = HistoryTab(self.tabs, self)
            self.tabs.add(self.history, text=' История ')
            self.updates = UpdatesTab(self.tabs, settings)
            self.tabs.add(self.updates, text=' Обновления ')
            self.updates.maybe_start()
        box.rowconfigure(11, weight=1)
        box.columnconfigure(0, weight=1)
        self.url = tk.StringVar()
        folder = download_directory(settings.get('download_directory'))
        self.path = tk.StringVar(value=str(folder))
        self.status = tk.StringVar()
        # Одновременно работает одна задача. Её итог заменяет последнее обновление.
        self.events = deque(maxlen=1)
        self.busy = False
        self.control = None
        self.closing = False
        self.last_folder = None
        self.folder_results = deque()
        self.delay = None
        ttk.Label(box, text='Ссылка на видео VK или RUTUBE').grid(row=0, sticky='w')
        ttk.Label(box, text='F1 · Справка').grid(row=0, column=1, sticky='e')
        self.entry = ttk.Entry(box, textvariable=self.url, width=52)
        self.entry.grid(row=1, columnspan=2, sticky='ew', pady=(5, 14))
        self.entry.focus_set()
        ttk.Label(box, text='Папка сохранения').grid(row=2, sticky='w')
        self.folder_entry = ttk.Entry(box, textvariable=self.path, state='readonly')
        self.folder_entry.grid(
            row=3, sticky='ew', padx=(0, 10), pady=5)
        self.pick = ttk.Button(box, text='Выбрать…', command=self.choose)
        self.pick.grid(row=3, column=1, sticky='ew')
        ttk.Label(box, text='Разрешение').grid(row=4, sticky='w', pady=(10, 4))
        controls = ttk.Frame(box)
        controls.grid(row=5, column=0, sticky='ew', padx=(0, 10))
        self.quality = ttk.Combobox(controls, state='disabled', width=12)
        self.quality.pack(side='left')
        self.add_button = ttk.Button(controls, text='Добавить в очередь', command=self.enqueue)
        if not minimal:
            self.add_button.pack(side='left', padx=6)
        self.pause_button = ttk.Button(controls, text='Пауза', width=12, state='disabled',
                                       command=self.toggle_pause)

        self.cancel_button = ttk.Button(controls, text='Отменить', state='disabled',
                                        command=self.cancel_download)
        self.cancel_button.pack(side='right')
        self.pause_button.pack(side='right', padx=6)
        self.quality.bind('<<ComboboxSelected>>', self.select_quality)
        self.save = ttk.Button(box, text='Скачать', command=self.start)
        self.save.grid(row=5, column=1, sticky='ew')
        ttk.Separator(box).grid(row=6, columnspan=2, sticky='ew', pady=7)
        self.status_view = Readout(box, self.status)
        self.status_view.grid(row=7, columnspan=2, sticky='ew')
        self.bar = ttk.Progressbar(box, maximum=100)
        self.bar.grid(row=8, columnspan=2, sticky='ew', pady=(8, 4))
        self.details = tk.StringVar()
        details = ttk.Label(box, textvariable=self.details)
        details.grid(row=9, columnspan=2, sticky='ew')
        details.bind('<Configure>', lambda e: details.configure(wraplength=max(1, e.width - 4)))
        if minimal:
            self.open_button = ttk.Button(box, text='Открыть папку с файлом', state='disabled',
                                          command=self.open_last_folder)
            self.open_button.grid(row=12, columnspan=2, sticky='e', pady=(8, 0))
        else:
            self.build_queue(box)
        self.url.trace_add('write', self.changed)
        self.entry.bind('<Return>', self.lookup)
        self.bind_shortcuts()
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.changed()
        self.poll()

    def bind_shortcuts(self):
        shortcuts = {
            'F2': ('Выбрать папку', self.pick),
            'F5': ('Скачать', self.save),
            'F8': ('Пауза или продолжение', self.pause_button),
            'F9': ('Отменить с подтверждением', self.cancel_button),
            'F10': ('Открыть папку с файлом', self.open_button),
        }
        help_text = 'Ctrl+L — перейти к ссылке\\nEnter — проверить ссылку\\n'
        if not self.minimal:
            shortcuts['F6'] = ('Добавить в очередь', self.add_button)
            shortcuts['F7'] = ('Запустить очередь', self.queue_button)
            help_text += 'Ctrl+F — поиск в истории\\nEnter в таблице — открыть строку\\n'
        help_text += '\\n' + '\\n'.join(f'{key} — {label}' for key, (label, _) in sorted(shortcuts.items(), key=lambda pair: int(pair[0][1:])))
        self.root.bind('<F1>', lambda _: messagebox.showinfo('Горячие клавиши', help_text))

        def focus(tab, field):
            self.tabs.select(tab)
            if field.instate(['!disabled']):
                field.focus_set()
                field.selection_range(0, 'end')
            else:
                tab.focus_set()
            return 'break'

        def invoke(button):
            if self.tabs.select() == str(self.download_tab) and button.instate(['!disabled']):
                button.invoke()
            return 'break'

        for key, (_, button) in shortcuts.items():
            self.root.bind(f'<{key}>', lambda _, b=button: invoke(b))
        for key in ('l', 'Cyrillic_de'):
            self.root.bind(f'<Control-{key}>', lambda _: focus(self.download_tab, self.entry))
        if self.minimal:
            return
        for key in ('f', 'Cyrillic_a'):
            self.root.bind(f'<Control-{key}>', lambda _: focus(self.history, self.history.search_entry))

    def build_queue(self, box):
        toolbar = ttk.Frame(box)
        toolbar.grid(row=10, columnspan=2, sticky='ew', pady=(12, 6))
        self.queue_title = tk.StringVar()
        ttk.Label(toolbar, textvariable=self.queue_title).pack(side='left')
        self.actions = {}
        for label, command in [('Удалить', self.remove_job), ('Повторить', self.retry_job),
                               ('Вниз', lambda: self.move_job(1)),
                               ('Вверх', lambda: self.move_job(-1))]:
            button = ttk.Button(toolbar, text=label, command=command)
            button.pack(side='right', padx=(4, 0))
            self.actions[label] = button

        panel = ttk.Frame(box)
        panel.grid(row=11, columnspan=2, sticky='nsew')
        self.table = ttk.Treeview(panel, columns=('title', 'quality', 'path', 'state'),
                                  show='headings', height=5, selectmode='browse')
        scroll = ttk.Scrollbar(panel, command=self.table.yview)
        scroll.pack(side='right', fill='y')
        self.table.configure(yscrollcommand=scroll.set)
        self.table.pack(fill='both', expand=True)
        for key, name, width, stretch in [('title', 'Видео', 215, True),
                                          ('quality', 'Качество', 90, False),
                                          ('path', 'Папка', 165, True),
                                          ('state', 'Статус', 130, False)]:
            self.table.heading(key, text=name)
            self.table.column(key, width=width, stretch=stretch, anchor='w')
        self.table.bind('<<TreeviewSelect>>', self.queue_buttons)
        self.table.bind('<Double-1>', self.job_info)
        self.table.bind('<Return>', self.job_info)

        bottom = ttk.Frame(box)
        bottom.grid(row=12, columnspan=2, sticky='ew', pady=(12, 0))
        self.queue_button = ttk.Button(bottom, text='Запустить очередь', command=self.next_job)
        self.queue_button.pack(side='left')
        self.open_button = ttk.Button(bottom, text='Открыть папку с файлом',
                                      state='disabled', command=self.open_last_folder)
        self.open_button.pack(side='right')
        self.refresh_queue()

    def selected_job(self):
        selection = self.table.selection()
        if selection:
            return self.jobs[self.table.index(selection[0])]
        return None

    def queue_buttons(self, event=None):
        if self.minimal:
            return
        job = self.selected_job()
        index = self.jobs.index(job) if job else -1
        allowed = {
            'Удалить': job is not None and job is not self.active,
            'Повторить': job and job.state in ('Ошибка', 'Отменено'),
            'Вверх': index > 0 and job is not self.active and self.jobs[index-1] is not self.active,
            'Вниз': 0 <= index < len(self.jobs)-1 and job is not self.active
                    and self.jobs[index+1] is not self.active,
        }
        for label, button in self.actions.items():
            button.configure(state='normal' if allowed[label] else 'disabled')
        waiting = sum(j.state == 'Ожидает' for j in self.jobs)
        self.queue_title.set(f'Очередь · ждут {waiting}')
        self.queue_button.configure(state='normal' if waiting and not self.busy else 'disabled')

    def refresh_queue(self, focus=None):
        # Сохраняем выделение при смене статуса, не перестраивая остальные строки.
        ids = {str(id(job)) for job in self.jobs}
        for key in self.table.get_children():
            if key not in ids:
                self.table.delete(key)
        for index, job in enumerate(self.jobs):
            key = str(id(job))
            values = (job.title, f'{job.height}p', str(job.folder), job.state)
            if self.table.exists(key):
                self.table.move(key, '', index)
                self.table.item(key, values=values)
            else:
                self.table.insert('', index, iid=key, values=values)
        if focus:
            key = str(id(focus))
            self.table.selection_set(key)
            self.table.see(key)
        self.queue_buttons()

    def persist_queue(self):
        try:
            save_jobs(self.queue_path, self.jobs)
        except OSError as exc:
            messagebox.showwarning('Очередь', f'Не удалось сохранить очередь. {exc}')

    def job_info(self, event):
        job = self.selected_job()
        if job:
            messagebox.showinfo('Задание', f'{job.title}\n{job.height}p · {job.state}\n'
                                f'{job.folder}\n{job.error}')

    def enqueue(self):
        if self.busy or not self.quality.get():
            return
        self.select_quality()
        job = Job(self.url.get().strip(), self.title, Path(self.path.get()), self.preferred)
        self.jobs.append(job)
        self.refresh_queue(job)
        self.persist_queue()
        self.url.set('')
        self.entry.focus_set()
        self.status.set('Добавлено. Вставьте следующую ссылку или запустите очередь.')

    def move_job(self, step):
        job = self.selected_job()
        if not job or job is self.active:
            return
        index = self.jobs.index(job)
        target = index + step
        if 0 <= target < len(self.jobs) and self.jobs[target] is not self.active:
            self.jobs[index], self.jobs[target] = self.jobs[target], job
            self.refresh_queue(job)
            self.persist_queue()

    def remove_job(self):
        job = self.selected_job()
        if job and job is not self.active:
            self.jobs.remove(job)
            self.refresh_queue()
            self.persist_queue()

    def retry_job(self):
        job = self.selected_job()
        if job and job.state in ('Ошибка', 'Отменено'):
            job.state, job.error = 'Ожидает', ''
            self.refresh_queue(job)
            self.persist_queue()

    def next_job(self):
        if self.busy or self.closing:
            return
        self.active = next((j for j in self.jobs if j.state == 'Ожидает'), None)
        if self.active:
            self.active.state = 'Загрузка'
            if self.delay:
                self.root.after_cancel(self.delay)
                self.delay = None
            self.refresh_queue(self.active)
            self.begin_download(self.active.url, self.active.folder, self.active.height)
        else:
            errors = sum(j.state == 'Ошибка' for j in self.jobs)
            cancelled = sum(j.state == 'Отменено' for j in self.jobs)
            self.status.set(f'Очередь завершена. Ошибок в списке — {errors}, отменено — {cancelled}.')

    def open_last_folder(self):
        folder = self.last_folder
        self.open_button.configure(state='disabled')

        def worker():
            try:
                open_folder(folder)
            except (OSError, subprocess.SubprocessError) as exc:
                self.folder_results.append(f'Не удалось открыть папку {folder}\n{exc}')
            else:
                self.folder_results.append(None)

        threading.Thread(target=worker, daemon=True).start()

    def choose(self):
        path = filedialog.askdirectory(initialdir=self.path.get(), mustexist=True)
        if path:
            self.path.set(path)

    def show_progress(self, progress):
        self.status.set(progress.stage)
        self.details.set(progress.details)
        if progress.percent is None:
            if str(self.bar['mode']) != 'indeterminate':
                self.bar.configure(mode='indeterminate', value=0)
                self.bar.start(15)
        else:
            if str(self.bar['mode']) == 'indeterminate':
                self.bar.stop()
            self.bar.configure(mode='determinate', value=progress.percent)

    def changed(self, *_):
        if self.delay:
            self.root.after_cancel(self.delay)
        self.requested_height = None
        self.quality.set('')
        self.quality.configure(values=(), state='disabled')
        self.save.configure(state='disabled')
        self.add_button.configure(state='disabled')
        self.show_progress(Progress('Вставьте ссылку. Список разрешений появится автоматически.', 0))
        self.delay = self.root.after(800, self.lookup)

    def lookup(self, event=None):
        if self.delay:
            self.root.after_cancel(self.delay)
            self.delay = None
        url = self.url.get().strip()
        if url and not self.busy:
            self.run('info', inspect_video, url)

    def select_quality(self, event=None):
        self.preferred = int(self.quality.get()[:-1])
        self.add_button.configure(state='normal')
        self.save.configure(state='normal')
        self.status.set(self.title)

    def toggle_pause(self):
        if not self.control or self.control.cancelled.is_set() or self.control.merging.is_set():
            return
        if self.control.running.is_set():
            self.control.pause()
            self.pause_button.configure(text='Продолжить')
            self.status.set('Приостановка…')
        else:
            self.control.resume()
            self.pause_button.configure(text='Пауза', state='disabled')
            self.status.set('Продолжение загрузки…')

    def cancel_download(self):
        ctrl = self.control
        prompt = 'Отменить загрузку и оставить загруженную часть?'
        if self.active:
            prompt += ' Очередь перейдёт к следующему заданию.'
        if ctrl and messagebox.askyesno('Видео VK и RUTUBE', prompt):
            if self.control is ctrl and not ctrl.merging.is_set():
                self.stop_download()

    def stop_download(self):
        self.control.cancel()
        self.pause_button.configure(state='disabled')
        self.cancel_button.configure(state='disabled')
        self.show_progress(Progress('Остановка загрузки…'))

    def start(self):
        self.select_quality()
        self.begin_download(self.url.get().strip(), Path(self.path.get()), self.preferred)

    def begin_download(self, url, folder, height):
        self.control = DownloadControl()
        self.cancel_button.configure(state='normal')
        self.run('save', download, url, folder, height,
                 lambda s: self.events.append(('status', s)), self.control)

    def run(self, kind, func, *args):
        self.busy = True
        self.show_progress(Progress('Получаю разрешения…' if kind == 'info' else 'Подготовка файла…'))
        self.queue_buttons()
        for widget in (self.add_button, self.save, self.entry, self.quality, self.pick):
            widget.configure(state='disabled')

        def worker():
            try:
                self.events.append((kind, func(*args)))
            except Cancelled:
                self.events.append(('cancelled', 'Загрузка отменена. Для докачки повторите загрузку в ту же папку.'))
            except Exception as exc:
                self.events.append(('error', error_message(exc)))

        threading.Thread(target=worker, daemon=(kind == 'info')).start()

    def poll(self):
        if self.history:
            self.history.poll()
            self.updates.poll()
        if self.folder_results:
            error = self.folder_results.popleft()
            self.open_button.configure(state='normal')
            if error:
                messagebox.showerror('Видео VK и RUTUBE', error)
        if self.events:
            kind, result = self.events.popleft()
            self.handle_event(kind, result)
        if self.closing and not self.busy:
            self.finish_close()
            return
        self.poll_id = self.root.after(100, self.poll)

    def handle_event(self, kind, result):
        if kind == 'status':
            if self.control:
                if self.control.cancelled.is_set():
                    return
                if self.control.merging.is_set():
                    self.cancel_button.configure(state='disabled')
                    self.pause_button.configure(state='disabled')
                elif not self.control.running.is_set():
                    if result.stage != 'На паузе':
                        return
                else:
                    self.pause_button.configure(state='normal' if result.details else 'disabled')
            if self.active:
                self.active.state = ('На паузе' if result.stage == 'На паузе' else
                                     'Объединение' if self.control.merging.is_set() else 'Загрузка')
                self.table.set(str(id(self.active)), 'state', self.active.state)
            self.show_progress(result)
            return
        if kind == 'save':
            if self.history and self.control and self.control.completed:
                self.history.submit(self.history.storage.add, self.control.completed)
            self.last_folder = self.active.folder if self.active else Path(self.path.get())
            self.open_button.configure(state='normal')
        self.control = None
        self.pause_button.configure(text='Пауза', state='disabled')
        self.cancel_button.configure(state='disabled')
        self.show_progress(Progress('', 100 if kind == 'save' else 0))
        self.busy = False
        self.entry.configure(state='normal')
        self.pick.configure(state='normal')
        if kind == 'info':
            title, heights = result
            self.quality.configure(values=[f'{h}p' for h in heights])
            self.title = title
            self.quality.configure(state='readonly')
            preferred = self.requested_height or self.preferred
            if preferred is not None and preferred not in heights:
                self.quality.set('')
                self.save.configure(state='disabled')
                self.status.set(f'{preferred}p недоступно. Выберите разрешение.')
            else:
                self.quality.current(heights.index(preferred) if preferred else 0)
                self.status.set(self.title)
        elif kind == 'error':
            self.status.set(result + '\nИсправьте данные или нажмите Enter в поле ссылки для повтора.')
        else:
            self.status.set(result)
        if self.quality.get():
            self.quality.configure(state='readonly')
            self.save.configure(state='normal')
            self.add_button.configure(state='normal')
        if self.active:
            job, self.active = self.active, None
            job.state = {'save': 'Готово', 'error': 'Ошибка', 'cancelled': 'Отменено'}[kind]
            if kind == 'error':
                job.error = result[:500]
            if self.closing and kind == 'cancelled':
                job.state = 'Ожидает'
            self.refresh_queue()
            self.persist_queue()
            self.next_job()
        else:
            self.queue_buttons()

    def close(self):
        if self.closing:
            return
        if self.busy:
            if not messagebox.askyesno('Видео VK и RUTUBE', 'Выйти? Временные файлы останутся в папке. '
                                       'Если идёт объединение, окно закроется после него.'):
                return
            if self.control:
                self.closing = True
                if not self.control.merging.is_set():
                    self.stop_download()
                return
        self.finish_close()

    def finish_close(self):
        root = self.root
        data = {
            'download_directory': self.path.get(),
            'preferred_resolution': self.preferred,
            'window': dict(width=root.winfo_width(), height=root.winfo_height(),
                           x=root.winfo_x(), y=root.winfo_y()),
        }
        try:
            if not self.minimal:
                data.update(auto_updates=self.updates.auto.get(), update_tag=self.updates.tag,
                            update_checked_at=self.updates.last)
                save_settings(self.config, data)
        except OSError as exc:
            messagebox.showwarning('Видео VK и RUTUBE', f'Не удалось сохранить настройки. {exc}')
        root.after_cancel(self.poll_id)
        if self.delay:
            root.after_cancel(self.delay)
        if self.history:
            self.history.pool.shutdown(wait=False)
        root.destroy()


def main(argv=None):
    parser = argparse.ArgumentParser(description='Загрузка ролика VK или RUTUBE')
    mode = parser.add_mutually_exclusive_group()
    parser.add_argument('--version', action='version', version=f'VK Downloader v{VERSION}')
    mode.add_argument('--check-updates', action='store_true', help='проверить выпуски на GitHub')
    mode.add_argument('--check', action='store_true', help='проверить зависимости')
    mode.add_argument('--minimal', action='store_true', help='открыть компактное окно')
    mode.add_argument('--list', metavar='URL', help='показать доступные разрешения')
    mode.add_argument('--download', metavar='URL', help='скачать без открытия окна')
    parser.add_argument('--height', type=int, help='высота видео, например 720')
    parser.add_argument('--folder', type=Path, help='существующая папка для сохранения')
    args = parser.parse_args(argv)
    if args.download is not None:
        if not args.height or args.height < 1 or args.folder is None:
            parser.error('Для скачивания укажите --height и --folder.')
    elif args.height is not None or args.folder is not None:
        parser.error('--height и --folder используются вместе с --download.')
    if args.check_updates:
        try:
            tag = check_updates()
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
        print(f'Установлена v{VERSION}.', update_message(tag))
        print(f'{RELEASES}/tag/{tag}')
        return 0
    if args.list is not None or args.download is not None:
        try:
            if args.list is not None:
                title, heights = inspect_video(args.list)
                print(title)
                print(' '.join(f'{h}p' for h in heights))
            else:
                control = DownloadControl()
                result = download(args.download, args.folder.expanduser().absolute(), args.height,
                                  lambda _: None, control)
                print(result)
                if control.completed:
                    print(control.completed.path)
            return 0
        except KeyboardInterrupt:
            return 130
        except Exception as exc:
            print(error_message(exc), file=sys.stderr)
            return 1
    if tk is None:
        sys.exit('Для окна нужен Tkinter. В Debian и Ubuntu установите python3-tk.')
    if args.check:
        from yt_dlp.version import __version__
        validate('https://vkvideo.ru/video-123_456')
        print(f'Python {sys.version.split()[0]}, Tk {tk.TkVersion}, yt-dlp {__version__}')
        if sys.platform == 'win32':
            print('HTTPS: Windows CryptoAPI (truststore)')
        if not shutil.which('ffmpeg'):
            sys.exit('FFmpeg не найден. Добавьте ffmpeg в PATH.')
        print('FFmpeg найден. Зависимости готовы.')
        return 0
    window = tk.Tk()
    Window(window, minimal=args.minimal)
    window.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
