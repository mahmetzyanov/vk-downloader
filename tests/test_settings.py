import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import vk_video as app


class Settings(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, HOME=tmp.name, XDG_CONFIG_HOME=str(self.home / 'cfg'))
        env.start()
        self.addCleanup(env.stop)
        self.path = app.config_path()

    def test_xdg(self):
        self.assertEqual(self.path, self.home / 'cfg/vk-downloader/config.json')
        for value in ('', 'relative'):
            os.environ['XDG_CONFIG_HOME'] = value
            self.assertEqual(app.config_path(), self.home / '.config/vk-downloader/config.json')

    def test_invalid_config(self):
        self.assertEqual(app.load_settings(self.path), {})
        self.path.parent.mkdir(parents=True)
        for content in (b'{', b'null', b'[]', b'\xff'):
            self.path.write_bytes(content)
            self.assertEqual(app.load_settings(self.path), {})

    def test_atomic_write(self):
        original = {'download_directory': '/Видео', 'preferred_resolution': 720}
        app.save_settings(self.path, original)
        with patch.object(Path, 'replace', side_effect=OSError), self.assertRaises(OSError):
            app.save_settings(self.path, {})
        self.assertEqual(app.load_settings(self.path), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_folder_fallback(self):
        self.assertEqual(app.download_directory('/missing/\x00'), self.home)
        videos = self.home / 'Videos'
        videos.mkdir()
        for value in ([], None, 'relative', str(self.home / 'deleted')):
            self.assertEqual(app.download_directory(value), videos)
        self.assertEqual(app.download_directory(str(self.home)), self.home)

    def test_geometry(self):
        self.assertIsNone(app.window_geometry({'width': 'invalid'}, 800, 600))
        self.assertIsNone(app.window_geometry([], 800, 600))
        rect = dict(width=3000, height=350, x=-200, y=700)
        self.assertEqual(app.window_geometry(rect, 800, 600), '800x350+0+250')

    @unittest.skipUnless(os.environ.get('DISPLAY'), 'Нужен дисплей или Xvfb')
    def test_window_restart_and_missing_quality(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{', encoding='utf-8')
        folder = self.home / 'Видео'
        folder.mkdir()
        url = 'https://vkvideo.ru/video-123_456'

        def lookup(window, result):
            window.url.set(url)
            with patch.object(app, 'inspect_video', side_effect=[result]):
                window.lookup()
                deadline = time.monotonic() + 5
                while window.busy and time.monotonic() < deadline:
                    window.root.update()
                    time.sleep(0.01)
                self.assertFalse(window.busy)

        first = app.Window(app.tk.Tk())
        first.root.geometry('640x400+20+30')
        first.root.update()
        with patch.object(app.filedialog, 'askdirectory', return_value=str(folder)):
            first.pick.invoke()
        lookup(first, ValueError('Ошибка ссылки'))
        self.assertTrue(first.save.instate(['disabled']))
        lookup(first, ('Ролик', [1080, 720]))
        self.assertEqual(first.quality.get(), '1080p')
        first.quality.current(1)
        first.quality.event_generate('<<ComboboxSelected>>')
        first.root.update()
        first.close()
        self.assertNotIn(url, self.path.read_text(encoding='utf-8'))

        second = app.Window(app.tk.Tk())
        second.root.update()
        self.assertEqual(second.path.get(), str(folder))
        self.assertEqual(second.root.geometry().split('+')[0], '640x400')
        lookup(second, ('Ролик', [1080, 720]))
        self.assertEqual(second.quality.get(), '720p')
        lookup(second, ('Другой ролик', [480]))
        self.assertEqual(second.quality.get(), '')
        self.assertTrue(second.save.instate(['disabled']))
        second.quality.current(0)
        second.quality.event_generate('<<ComboboxSelected>>')
        second.root.update()
        self.assertFalse(second.save.instate(['disabled']))
        with patch.object(app.messagebox, 'showwarning') as warning, patch.object(
                app, 'save_settings', side_effect=PermissionError):
            second.close()
            warning.assert_called_once()
