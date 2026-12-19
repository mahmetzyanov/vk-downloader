"""Запуск без VK, установленного пакета и реальных загрузок."""
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

import vk_video as app

URL = 'https://vkvideo.ru/video-123_456'


class TerminalTests(unittest.TestCase):
    def test_no_window(self):
        out = io.StringIO()
        with patch.object(app, 'tk', None), redirect_stdout(out):
            with patch.object(app, 'inspect_video', return_value=('Клип', [720, 360])):
                self.assertEqual(app.main(['--list', URL]), 0)
            with patch.object(app, 'download', return_value='Готово') as save:
                args = ['--download', URL, '--height', '720', '--folder', 'Мои видео']
                self.assertEqual(app.main(args), 0)
                self.assertEqual(save.call_args.args[:3], (URL, Path.cwd() / 'Мои видео', 720))
        self.assertIn('720p 360p', out.getvalue())

    def test_reject_invalid_arguments(self):
        with redirect_stderr(io.StringIO()), patch.object(app, 'download') as save:
            for args in (['--download', URL], ['--height', '360'],
                         ['--minimal', '--list', URL],
                         ['--download', URL, '--height', '-1', '--folder', '.']):
                with self.assertRaises(SystemExit) as error:
                    app.main(args)
                self.assertEqual(error.exception.code, 2)
            save.assert_not_called()
            self.assertEqual(app.main(['--list', 'https://example.org']), 1)


@unittest.skipUnless(os.environ.get('DISPLAY') or sys.platform == 'win32', 'Нужен графический сеанс')
class CompactTests(unittest.TestCase):
    def test_minimal(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with patch.object(app, 'config_path', return_value=folder / 'config.json'):
                root = app.tk.Tk()
                win = app.Window(root, minimal=True)
                try:
                    root.geometry('520x370')
                    root.update()
                    self.assertIsNone(win.history)
                    self.assertFalse(win.add_button.winfo_ismapped())
                    self.assertFalse(root.bind('<F7>'))
                    self.assertLessEqual(win.open_button.winfo_rooty() - root.winfo_rooty()
                                         + win.open_button.winfo_height(), root.winfo_height())
                    win.url.set(URL)
                    win.handle_event('info', ('Ролик', [720, 360]))
                    self.assertEqual(win.quality.get(), '720p')
                    with patch.object(win, 'begin_download') as save:
                        win.save.invoke()
                        save.assert_called_once_with(URL, Path(win.path.get()), 720)
                finally:
                    win.finish_close()
                self.assertFalse(list(folder.iterdir()))
