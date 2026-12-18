"""Локальные проверки истории без доступа к VK."""
import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import vk_video as app

URL = 'https://vkvideo.ru/video-123_456'


def entry(folder, title="Съёмка 'Лето'"):
    return app.HistoryEntry(title, URL, 720, folder / 'Видео.mp4', 123, '18.12.2026 12:00:00')


class HistoryTests(unittest.TestCase):
    def test_persistence_and_safe_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / 'config' / 'history.sqlite3'
            first = entry(folder)
            first.path.write_bytes(b'video')
            db = app.History(path)
            db.add(first)
            db.add(entry(folder, 'Второе'))
            restored = app.History(path)
            latest, earlier = restored.read()
            self.assertEqual(latest.title, 'Второе')
            self.assertEqual(earlier, replace(first, key=earlier.key))
            restored.remove(latest.key)
            self.assertEqual(db.read(), [earlier])
            restored.clear()
            self.assertEqual(db.read(), [])
            self.assertEqual(first.path.read_bytes(), b'video')

    def test_missing_and_unsupported_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                app.play_video(Path(tmp) / 'gone.mp4')
            with self.assertRaises(ValueError):
                app.play_video(Path(tmp) / 'unsafe.exe')


@unittest.skipUnless(os.environ.get('DISPLAY'), 'Нужен дисплей или Xvfb')
class HistoryWindowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        config = patch.object(app, 'config_path', return_value=self.folder / 'config.json')
        config.start()
        self.addCleanup(config.stop)
        self.win = app.Window(app.tk.Tk())
        self.addCleanup(self.win.finish_close)
        self.tab = self.win.history

    def wait(self, condition):
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            self.win.root.update()
            time.sleep(0.01)
        self.assertTrue(condition())

    def test_single_queue_search_actions(self):
        w, tab = self.win, self.tab

        def transfer(url, folder, height, report, control):
            control.completed = entry(folder, 'Очередь' if w.active else 'Лето')
            return 'Готово'

        with patch.object(app, 'download', transfer):
            w.begin_download(URL, self.folder, 720)
            self.wait(lambda: len(tab.entries) == 1)
            w.jobs.append(app.Job(URL, 'Очередь', self.folder, 720))
            w.refresh_queue()
            w.queue_button.invoke()
            self.wait(lambda: len(tab.entries) == 2)
        w.tabs.select(tab)
        tab.search.set('лЕТ')
        key, = tab.table.get_children()
        tab.table.selection_set(key)
        w.root.update()
        self.assertEqual(tab.link.get(), URL)
        with patch.object(app, 'play_video') as play, patch.object(app, 'open_folder') as show:
            tab.open_item()
            tab.open_item(folder=True)
            self.wait(lambda: show.called)
            play.assert_called_once_with(entry(self.folder).path)
            show.assert_called_once_with(self.folder)
        with patch.object(app, 'inspect_video', return_value=('Лето', [1080, 720])):
            tab.repeat()
            self.wait(lambda: not w.busy)
        self.assertEqual(w.tabs.select(), str(w.download_tab))
        self.assertEqual((w.url.get(), w.quality.get(), w.path.get()), (URL, '720p', str(self.folder)))
        with patch.object(app.messagebox, 'askyesno', return_value=False):
            tab.clear()
        self.assertEqual(len(tab.storage.read()), 2)
        with patch.object(app.messagebox, 'askyesno', return_value=True):
            tab.clear()
            self.wait(lambda: not tab.entries)
