# /// script
# requires-python = ">=3.10"
# dependencies = ["yt-dlp", "truststore>=0.10.1; sys_platform == 'win32'"]
# ///
# Запуск: uv run vk_video.py
# Проверка зависимостей без открытия окна: uv run vk_video.py --check

"""Загрузка одного открытого ролика VK. Python 3.10+, Tkinter, yt-dlp, FFmpeg."""
import json
import logging
import os
import subprocess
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
    options = dict(OPTIONS, format=f'bv[height={height}]+ba/b[height={height}]',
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
    if logger.restarted:
        return 'Готово. Сервер не поддержал докачку, поток скачан заново.'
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


def open_folder(folder):
    if not folder.is_dir():
        raise FileNotFoundError(f'Папка недоступна: {folder}')
    if sys.platform == 'win32':
        os.startfile(str(folder))
    else:
        opener = 'open' if sys.platform == 'darwin' else 'xdg-open'
        subprocess.run([opener, str(folder)], check=True)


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
        self.control = None
        self.closing = False
        self.last_folder = None
        self.folder_results = deque()
        self.delay = None
        ttk.Label(box, text='Ссылка на видео').grid(row=0, sticky='w')
        self.entry = ttk.Entry(box, textvariable=self.url, width=52)
        self.entry.grid(row=1, columnspan=2, sticky='ew', pady=(5, 14))
        self.entry.focus_set()
        folder_row = ttk.Frame(box)
        folder_row.grid(row=2, columnspan=2, sticky='ew')
        ttk.Label(folder_row, text='Папка сохранения').pack(side='left')
        self.open_button = ttk.Button(folder_row, text='Открыть папку с файлом',
                                      state='disabled', command=self.open_last_folder)
        self.open_button.pack(side='right')
        ttk.Entry(box, textvariable=self.path, state='readonly').grid(
            row=3, sticky='ew', padx=(0, 10), pady=5)
        self.pick = ttk.Button(box, text='Выбрать…', command=self.choose)
        self.pick.grid(row=3, column=1, sticky='ew')
        ttk.Label(box, text='Разрешение').grid(row=4, sticky='w', pady=(10, 4))
        controls = ttk.Frame(box)
        controls.grid(row=5, column=0, sticky='ew', padx=(0, 10))
        self.quality = ttk.Combobox(controls, state='disabled', width=12)
        self.quality.pack(side='left')
        self.pause_button = ttk.Button(controls, text='Пауза', width=12, state='disabled',
                                       command=self.toggle_pause)

        self.cancel_button = ttk.Button(controls, text='Отменить', state='disabled',
                                        command=self.cancel_download)
        self.cancel_button.pack(side='right')
        self.pause_button.pack(side='right', padx=6)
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
        if ctrl and messagebox.askyesno('Видео VK', 'Отменить загрузку и оставить загруженную часть?'):
            if self.control is ctrl and not ctrl.merging.is_set():
                self.stop_download()

    def stop_download(self):
        self.control.cancel()
        self.pause_button.configure(state='disabled')
        self.cancel_button.configure(state='disabled')
        self.show_progress(Progress('Остановка загрузки…'))

    def start(self):
        self.control = DownloadControl()
        self.cancel_button.configure(state='normal')
        self.select_quality()
        self.run('save', download, self.url.get().strip(), Path(self.path.get()),
                 int(self.quality.get()[:-1]), lambda s: self.events.append(('status', s)), self.control)

    def run(self, kind, func, *args):
        self.busy = True
        self.show_progress(Progress('Получаю разрешения…' if kind == 'info' else 'Подготовка файла…'))
        for widget in (self.save, self.entry, self.quality, self.pick):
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
        if self.folder_results:
            error = self.folder_results.popleft()
            self.open_button.configure(state='normal')
            if error:
                messagebox.showerror('Видео VK', error)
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
            self.show_progress(result)
            return
        if kind == 'save':
            # Пока идёт загрузка, поле папки заблокировано.
            self.last_folder = Path(self.path.get())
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
        if self.closing:
            return
        if self.busy:
            if not messagebox.askyesno('Видео VK', 'Выйти? Временные файлы останутся в папке. '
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
