# /// script
# requires-python = ">=3.10"
# dependencies = ["yt-dlp"]
# ///
# Запуск: uv run vk_video.py
# Проверка зависимостей без открытия окна: uv run vk_video.py --check

"""Загрузка одного открытого ролика VK. Python 3.10+, Tkinter, yt-dlp, FFmpeg."""
import sys
import queue
import shutil
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk, filedialog, messagebox
from urllib.parse import urlsplit

from yt_dlp import YoutubeDL
from yt_dlp.extractor.vk import VKIE

OPTIONS = dict(quiet=True, noprogress=True, no_warnings=True, noplaylist=True, socket_timeout=20,
               retries=2, fragment_retries=2, nocolor=True)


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
            size = data.get('total_bytes') or data.get('total_bytes_estimate')
            done = data.get('downloaded_bytes', 0)
            report(f'Загрузка текущего потока · {done / size:.0%}' if size
                   else f'Загружено {done / 1024**2:.1f} МБ')
        elif data['status'] == 'finished':
            report('Обработка файла…')

    check_space()
    options = dict(OPTIONS, format=f'bv[height={height}]+ba/b[height={height}]',
                   paths={'home': str(folder)}, overwrites=False,
                   outtmpl=f'%(title).100B [%(id)s] {height}p.%(ext)s',
                   progress_hooks=[progress])
    with YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=False)
        streams = info.get('requested_formats') or [info]
        size = sum(s.get('filesize') or s.get('filesize_approx') or 0 for s in streams)
        check_space(size * (2 if len(streams) > 1 else 1))
        ydl.process_info(info)
    return 'Готово. Файл в выбранной папке. Существующие файлы сохранены.'


class Window:
    def __init__(self, root):
        self.root = root
        root.title('Видео VK')
        root.minsize(550, 300)
        root.columnconfigure(0, weight=1)
        box = ttk.Frame(root, padding=20)
        box.grid(sticky='ew')
        box.columnconfigure(0, weight=1)
        self.url = tk.StringVar()
        videos = Path.home() / 'Videos'
        self.path = tk.StringVar(value=str(videos if videos.is_dir() else Path.home()))
        self.status = tk.StringVar()
        self.events = queue.SimpleQueue()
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
        self.save = ttk.Button(box, text='Скачать', command=self.start)
        self.save.grid(row=5, column=1, sticky='ew')
        ttk.Separator(box).grid(row=6, columnspan=2, sticky='ew', pady=14)
        ttk.Label(box, textvariable=self.status, wraplength=495).grid(
            row=7, columnspan=2, sticky='w')
        self.url.trace_add('write', self.changed)
        self.entry.bind('<Return>', self.lookup)
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.changed()
        self.poll()

    def choose(self):
        path = filedialog.askdirectory(initialdir=self.path.get(), mustexist=True)
        if path:
            self.path.set(path)

    def changed(self, *_):
        if self.delay:
            self.root.after_cancel(self.delay)
        self.quality.set('')
        self.quality.configure(values=(), state='disabled')
        self.save.configure(state='disabled')
        self.status.set('Вставьте ссылку. Список разрешений появится автоматически.')
        self.delay = self.root.after(800, self.lookup)

    def lookup(self, event=None):
        if self.delay:
            self.root.after_cancel(self.delay)
            self.delay = None
        url = self.url.get().strip()
        if url and not self.busy:
            self.run('info', inspect_video, url)

    def start(self):
        self.run('save', download, self.url.get().strip(), Path(self.path.get()),
                 int(self.quality.get()[:-1]), lambda s: self.events.put(('status', s)))

    def run(self, kind, func, *args):
        self.busy = True
        self.status.set('Получаю разрешения…' if kind == 'info' else 'Подготовка файла…')
        for widget in (self.save, self.entry, self.quality, self.pick):
            widget.configure(state='disabled')

        def worker():
            try:
                self.events.put((kind, func(*args)))
            except Exception as exc:
                self.events.put(('error', str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        while not self.events.empty():
            kind, result = self.events.get()
            if kind == 'status':
                self.status.set(result)
                continue
            self.busy = False
            self.entry.configure(state='normal')
            self.pick.configure(state='normal')
            if kind == 'info':
                title, heights = result
                self.quality.configure(values=[f'{h}p' for h in heights])
                self.quality.current(0)
                self.status.set(title[:140])
            elif kind == 'error':
                self.status.set(result[:320] + '\nИсправьте данные или нажмите Enter в поле ссылки для повтора.')
            else:
                self.status.set(result)
            if self.quality.get():
                self.quality.configure(state='readonly')
                self.save.configure(state='normal')
        self.root.after(100, self.poll)

    def close(self):
        if not self.busy or messagebox.askyesno('Видео VK', 'Прервать операцию и выйти?'):
            self.root.destroy()


if __name__ == '__main__':
    if sys.argv[1:] == ['--check']:
        from yt_dlp.version import __version__
        validate('https://vkvideo.ru/video-123_456')
        print(f'Python {sys.version.split()[0]}, Tk {tk.TkVersion}, yt-dlp {__version__}')
        if not shutil.which('ffmpeg'):
            sys.exit('FFmpeg не найден. Установите его через sudo apt install ffmpeg')
        print('FFmpeg найден. Зависимости готовы.')
        sys.exit(0)
    window = tk.Tk()
    app = Window(window)
    window.mainloop()
