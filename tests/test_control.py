"""Управление загрузкой. Все сетевые запросы ограничены локальным сервером."""
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import vk_video as app

URL = 'https://vkvideo.ru/video-123_456'
PAYLOAD = bytes(range(256)) * 2048


class ControlTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.ranges = []
        self.support = True
        case = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                requested = self.headers.get('Range')
                case.ranges.append(requested)
                start = 0
                if requested and case.support:
                    start = int(requested.split('=')[1].split('-')[0])
                    self.send_response(206)
                    self.send_header('Content-Range', f'bytes {start}-{len(PAYLOAD)-1}/{len(PAYLOAD)}')
                else:
                    self.send_response(200)
                self.send_header('Content-Length', str(len(PAYLOAD) - start))
                self.end_headers()
                try:
                    self.wfile.write(PAYLOAD[start:])
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                    pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)

        def fixture(*args):
            return dict(id='456', title='test', url=f'http://127.0.0.1:{server.server_port}/v.mp4',
                        height=720, ext='mp4', filesize=len(PAYLOAD))

        for mock in (patch.object(app.VKIE, '_real_extract', fixture),
                     patch.dict(app.OPTIONS, proxy='', retries=0),
                     patch.object(app.shutil, 'which', return_value=None)):
            mock.start()
            self.addCleanup(mock.stop)
        app.shutil.which.side_effect = lambda name, *a, **kw: 'ffmpeg' if name == 'ffmpeg' else None

    def transfer(self, cancel=False):
        ctrl = app.DownloadControl()
        offsets = []

        def report(progress):
            if progress.details and not offsets:
                ctrl.pause()
            if progress.stage == 'На паузе':
                partial = next(self.folder.glob('*.part'))
                offsets.append(partial.stat().st_size)
                self.assertGreater(offsets[0], 0)
                self.assertLess(offsets[0], len(PAYLOAD))
                if cancel:
                    ctrl.cancel()
                else:
                    ctrl.resume()

        message = app.download(URL, self.folder, 720, report, ctrl)
        self.assertEqual(self.ranges[-1], f'bytes={offsets[0]}-')
        self.assertEqual(next(self.folder.glob('*.mp4')).read_bytes(), PAYLOAD)
        self.assertFalse(list(self.folder.glob('*.part')))
        return message

    def test_history_uses_final_file_once(self):
        ctrl = app.DownloadControl()
        app.download(URL, self.folder, 720, lambda _: None, ctrl)
        item = ctrl.completed
        self.assertEqual(item.path, next(self.folder.glob("*.mp4")))
        self.assertEqual((item.title, item.url, item.height, item.size), ("test", URL, 720, len(PAYLOAD)))
        again = app.DownloadControl()
        app.download(URL, self.folder, 720, lambda _: None, again)
        self.assertIsNone(again.completed)

    def test_pause_resume_http(self):
        self.assertNotIn('заново', self.transfer())

    def test_server_ignores_range(self):
        self.support = False
        self.assertIn('заново', self.transfer())

    def test_cancel_and_retry(self):
        with self.assertRaises(app.Cancelled):
            self.transfer(cancel=True)
        size = next(self.folder.glob('*.part')).stat().st_size
        app.download(URL, self.folder, 720, lambda _: None)
        self.assertEqual(self.ranges[-1], f'bytes={size}-')
        self.assertEqual(next(self.folder.glob('*.mp4')).read_bytes(), PAYLOAD)


@unittest.skipUnless(os.environ.get('DISPLAY'), 'Нужен дисплей или Xvfb')
class WindowTests(unittest.TestCase):
    def test_pause_resume_and_exit(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, XDG_CONFIG_HOME=tmp):
            win = app.Window(app.tk.Tk())
            win.url.set(URL)
            win.handle_event('info', ('Видео', [720]))
            win.root.update()

            def transfer(url, folder, height, report, control):
                while True:
                    report(app.Progress('Видео', 50, '5 МБ'))
                    if not control.running.is_set():
                        control.wait(report, 50)
                    control.check()
                    time.sleep(0.01)

            def wait_for(condition):
                end = time.monotonic() + 4
                while not condition() and time.monotonic() < end:
                    win.root.update()
                    time.sleep(0.01)
                self.assertTrue(condition())

            with patch.object(app, 'download', transfer):
                win.save.invoke()
                try:
                    wait_for(lambda: win.pause_button.instate(['!disabled']))
                    win.pause_button.invoke()
                    wait_for(lambda: win.status.get() == 'На паузе')
                    with patch.object(app.messagebox, 'askyesno', return_value=False):
                        win.cancel_button.invoke()
                    self.assertFalse(win.control.cancelled.is_set())
                    win.pause_button.invoke()
                    wait_for(lambda: win.status.get() == 'Видео')
                    with patch.object(app.messagebox, 'askyesno', return_value=True):
                        win.close()
                    wait_for(lambda: not win.busy)
                    self.assertTrue(win.config.exists())
                finally:
                    if win.control:
                        win.control.cancel()


class FolderTests(unittest.TestCase):
    def test_native_opener(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'Видео & тест'
            folder.mkdir()
            if app.sys.platform == 'win32':
                with patch.object(os, 'startfile') as start:
                    app.open_folder(folder)
                    start.assert_called_once_with(str(folder))
            else:
                with patch.object(app.subprocess, 'run') as run:
                    app.open_folder(folder)
                    opener = 'open' if app.sys.platform == 'darwin' else 'xdg-open'
                    run.assert_called_once_with([opener, str(folder)], check=True)

    def test_missing_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                app.open_folder(Path(tmp) / 'missing')

    @unittest.skipUnless(os.environ.get('DISPLAY'), 'Нужен дисплей или Xvfb')
    def test_last_successful_folder(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, XDG_CONFIG_HOME=tmp):
            win = app.Window(app.tk.Tk())
            try:
                win.root.update()
                self.assertTrue(win.open_button.instate(['disabled']))
                win.path.set(tmp)
                win.handle_event('save', 'Готово')
                win.path.set(str(Path(tmp) / 'other'))
                win.handle_event('cancelled', 'Отмена')
                win.handle_event('error', 'Ошибка')
                with patch.object(app, 'open_folder') as opener:
                    win.open_button.invoke()
                    deadline = time.monotonic() + 3
                    while win.open_button.instate(['disabled']) and time.monotonic() < deadline:
                        win.root.update()
                        time.sleep(0.01)
                    opener.assert_called_once_with(Path(tmp))
                    self.assertTrue(win.open_button.instate(['!disabled']))
            finally:
                win.close()
