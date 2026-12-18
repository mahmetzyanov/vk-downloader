# /// script
# requires-python = ">=3.10"
# dependencies = ["yt-dlp", "truststore>=0.10.1; sys_platform == 'win32'"]
# ///
# Запуск: uv run vk_video.py
# Проверка зависимостей без открытия окна: uv run vk_video.py --check

"""Загрузка одного открытого ролика VK. Python 3.10+, Tkinter, yt-dlp, FFmpeg."""
import json
import os
import sys
import tempfile
import shutil
import threading
import tkinter as tk
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from tkinter import ttk, filedialog, messagebox
from urllib.parse import urlsplit

# Подключаем Windows CryptoAPI до импорта сетевых модулей yt-dlp.
# При импорте приложения из других программ не меняем глобальный SSL-контекст.
if __name__ == '__main__' and sys.platform == 'win32':
    import truststore
    truststore.inject_into_ssl()

from yt_dlp import YoutubeDL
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
    hosts = ('vk.ru', 'vk.com', 'vkvideo.ru')
    if (parts.hostname not in hosts and
            parts.hostname not in ['m.' + h for h in hosts]) or not VKIE.suitable(url):
        raise ValueError('Вставьте прямую ссылку на ролик с vk.com, vk.ru или vkvideo.ru.')


def inspect_video(url):
    validate(url)
    with YoutubeDL(OPTIONS) as ydl:
        info = ydl.extract_info(url, download=False)
    formats = info.get('formats') or [info]
    audio = any(f.get('vcodec') == 'none' and f.get('acodec') != 'none'
                for f in formats)
    heights = sorted({int(f['height']) for f in formats if f.get('height')
                      and f.get('vcodec') != 'none' and not f.get('has_drm')
                      and (audio or f.get('acodec') != 'none')}, reverse=True)
    if not heights or info.get('is_live'):
        raise ValueError('Нет доступных разрешений для скачивания этого ролика.')
    return info.get('title') or 'Видео VK', heights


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


def download(url, folder, height, report):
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
        if data['status'] == 'downloading':
            check_space()
            report(download_progress(data))
        elif data['status'] == 'finished':
            report(Progress('Обработка файла…'))

    def postprocess(data):
        if data.get('postprocessor') == 'Merger' and data.get('status') == 'started':
            report(Progress('FFmpeg · Объединение видео и звука…'))

    check_space()
    options = dict(OPTIONS, format=f'bv[height={height}]+ba/b[height={height}]',
                   paths={'home': str(folder)}, overwrites=False,
                   outtmpl=f'%(title).100B [%(id)s] {height}p.%(ext)s',
                   progress_hooks=[progress], postprocessor_hooks=[postprocess])
    with YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=False)
        streams = info.get('requested_formats') or [info]
        size = sum(s.get('filesize') or s.get('filesize_approx') or 0 for s in streams)
        check_space(size * (2 if len(streams) > 1 else 1))
        ydl.process_info(info)
    return 'Готово. Файл в выбранной папке. Существующие файлы сохранены.'


MIN_WIDTH, MIN_HEIGHT = 550, 350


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


class Window:
    def __init__(self, root):
        self.root = root
        root.title('Видео VK')
        root.minsize(MIN_WIDTH, MIN_HEIGHT)
        self.config = config_path()
        settings = load_settings(self.config)
        self.preferred = settings.get('preferred_resolution')
        if type(self.preferred) is not int or not 0 < self.preferred <= 65535:
            self.preferred = None
        geometry = window_geometry(settings.get('window'), root.winfo_screenwidth(),
                                   root.winfo_screenheight())
        if geometry:
            root.geometry(geometry)
        root.columnconfigure(0, weight=1)
        box = ttk.Frame(root, padding=20)
        box.grid(sticky='ew')
        box.columnconfigure(0, weight=1)
        self.url = tk.StringVar()
        folder = download_directory(settings.get('download_directory'))
        self.path = tk.StringVar(value=str(folder))
        self.status = tk.StringVar()
        # Одновременно работает одна задача. Её итог заменяет последнее обновление.
        self.events = deque(maxlen=1)
        self.busy = False
        self.delay = None
        ttk.Label(box, text='Ссылка на видео').grid(row=0, sticky='w')
        self.entry = ttk.Entry(box, textvariable=self.url, width=52)
        self.entry.grid(row=1, columnspan=2, sticky='ew', pady=(5, 14))
        self.entry.focus_set()
        ttk.Label(box, text='Папка сохранения').grid(row=2, sticky='w')
        ttk.Entry(box, textvariable=self.path, state='readonly').grid(
            row=3, sticky='ew', padx=(0, 10), pady=5)
        self.pick = ttk.Button(box, text='Выбрать…', command=self.choose)
        self.pick.grid(row=3, column=1, sticky='ew')
        ttk.Label(box, text='Разрешение').grid(row=4, sticky='w', pady=(10, 4))
        self.quality = ttk.Combobox(box, state='disabled', width=15)
        self.quality.grid(row=5, sticky='w')
        self.quality.bind('<<ComboboxSelected>>', self.select_quality)
        self.save = ttk.Button(box, text='Скачать', command=self.start)
        self.save.grid(row=5, column=1, sticky='ew')
        ttk.Separator(box).grid(row=6, columnspan=2, sticky='ew', pady=14)
        ttk.Label(box, textvariable=self.status, wraplength=495).grid(
            row=7, columnspan=2, sticky='w')
        self.bar = ttk.Progressbar(box, maximum=100)
        self.bar.grid(row=8, columnspan=2, sticky='ew', pady=(8, 4))
        self.details = tk.StringVar()
        ttk.Label(box, textvariable=self.details, wraplength=495).grid(
            row=9, columnspan=2, sticky='w')
        self.url.trace_add('write', self.changed)
        self.entry.bind('<Return>', self.lookup)
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.changed()
        self.poll()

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
        self.quality.set('')
        self.quality.configure(values=(), state='disabled')
        self.save.configure(state='disabled')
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
        self.save.configure(state='normal')
        self.status.set(self.title)

    def start(self):
        self.select_quality()
        self.run('save', download, self.url.get().strip(), Path(self.path.get()),
                 int(self.quality.get()[:-1]), lambda s: self.events.append(('status', s)))

    def run(self, kind, func, *args):
        self.busy = True
        self.show_progress(Progress('Получаю разрешения…' if kind == 'info' else 'Подготовка файла…'))
        for widget in (self.save, self.entry, self.quality, self.pick):
            widget.configure(state='disabled')

        def worker():
            try:
                self.events.append((kind, func(*args)))
            except Exception as exc:
                self.events.append(('error', error_message(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        if self.events:
            kind, result = self.events.popleft()
            self.handle_event(kind, result)
        self.poll_id = self.root.after(100, self.poll)

    def handle_event(self, kind, result):
        if kind == 'status':
            self.show_progress(result)
            return
        self.show_progress(Progress('', 100 if kind == 'save' else 0))
        self.busy = False
        self.entry.configure(state='normal')
        self.pick.configure(state='normal')
        if kind == 'info':
            title, heights = result
            self.quality.configure(values=[f'{h}p' for h in heights])
            self.title = title[:140]
            self.quality.configure(state='readonly')
            if self.preferred is not None and self.preferred not in heights:
                self.quality.set('')
                self.save.configure(state='disabled')
                self.status.set(f'{self.preferred}p недоступно. Выберите разрешение.')
            else:
                self.quality.current(heights.index(self.preferred) if self.preferred else 0)
                self.status.set(self.title)
        elif kind == 'error':
            self.status.set(result[:320] + '\nИсправьте данные или нажмите Enter в поле ссылки для повтора.')
        else:
            self.status.set(result)
        if self.quality.get():
            self.quality.configure(state='readonly')
            self.save.configure(state='normal')


    def close(self):
        if not self.busy or messagebox.askyesno('Видео VK', 'Прервать операцию и выйти?'):
            root = self.root
            data = {
                'download_directory': self.path.get(),
                'preferred_resolution': self.preferred,
                'window': dict(width=root.winfo_width(), height=root.winfo_height(),
                               x=root.winfo_x(), y=root.winfo_y()),
            }
            try:
                save_settings(self.config, data)
            except OSError as exc:
                messagebox.showwarning('Видео VK', f'Не удалось сохранить настройки. {exc}')
            root.after_cancel(self.poll_id)
            if self.delay:
                root.after_cancel(self.delay)
            root.destroy()


if __name__ == '__main__':
    if sys.argv[1:] == ['--check']:
        from yt_dlp.version import __version__
        validate('https://vkvideo.ru/video-123_456')
        print(f'Python {sys.version.split()[0]}, Tk {tk.TkVersion}, yt-dlp {__version__}')
        if sys.platform == 'win32':
            print('HTTPS: Windows CryptoAPI (truststore)')
        if not shutil.which('ffmpeg'):
            sys.exit('FFmpeg не найден. Установите его через sudo apt install ffmpeg')
        print('FFmpeg найден. Зависимости готовы.')
        sys.exit(0)
    window = tk.Tk()
    app = Window(window)
    window.mainloop()
