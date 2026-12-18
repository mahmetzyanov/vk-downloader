"""Проверка очереди без обращений к VK."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import vk_video as app


def job(folder, index, state='Ожидает'):
    return app.Job(f'https://vkvideo.ru/video-1_{index}', f'Видео {index}',
                   folder, 360 * index, state)


class StorageTests(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'queue.json'
            items = [job(path.parent, i, s) for i, s in enumerate(
                ['Готово', 'На паузе', 'Ошибка', 'Отменено', 'Загрузка'], 1)]
            app.save_jobs(path, items)
            restored = app.load_jobs(path)
            self.assertEqual([j.record() for j in restored], [j.record() for j in items[1:]])
            self.assertEqual([j.state for j in restored],
                             ['Ожидает', 'Ошибка', 'Отменено', 'Ожидает'])
            self.assertNotIn(items[0].url, path.read_text(encoding='utf-8'))

    def test_invalid_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'queue.json'
            self.assertEqual(app.load_jobs(path), [])
            path.write_bytes(b'{')
            self.assertEqual(app.load_jobs(path), [])
            good = job(path.parent, 1).record()
            app.save_settings(path, {'jobs': [
                1, None, {}, dict(good, height=True), dict(good, folder='relative'),
                dict(good, url='https://example.org/video-1_2'), good]})
            self.assertEqual([j.record() for j in app.load_jobs(path)], [good])


@unittest.skipUnless(os.environ.get('DISPLAY'), 'Нужен дисплей или Xvfb')
class QueueWindowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, XDG_CONFIG_HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.folder = Path(tmp.name)
        self.win = app.Window(app.tk.Tk())
        self.win.root.update()

    def tearDown(self):
        self.win.finish_close()

    def wait(self):
        deadline = time.monotonic() + 5
        while self.win.busy and time.monotonic() < deadline:
            self.win.root.update()
            time.sleep(0.01)
        self.assertFalse(self.win.busy)

    def add(self, index):
        w = self.win
        item = job(self.folder / str(index), index)
        w.url.set(item.url)
        w.path.set(str(item.folder))
        w.handle_event('info', (item.title, [1080, 720, 360]))
        w.quality.set(f'{item.height}p')
        w.select_quality()
        w.add_button.invoke()
        self.assertFalse(w.url.get())

    def test_move_remove_and_restore(self):
        w = self.win
        self.add(1)
        self.add(2)
        w.actions['Вверх'].invoke()
        self.assertEqual([j.height for j in w.jobs], [720, 360])
        w.actions['Вниз'].invoke()
        w.actions['Удалить'].invoke()
        self.assertEqual([j.height for j in w.jobs], [360])
        w.close()
        self.win = app.Window(app.tk.Tk())
        self.win.root.update()
        self.assertEqual([j.height for j in self.win.jobs], [360])
        self.assertFalse(self.win.busy)

    def test_error_cancel_success_retry(self):
        w = self.win
        for i in (1, 2, 3):
            self.add(i)
        with patch.object(app, 'download', side_effect=[
                ValueError('Нет файла'), app.Cancelled(), 'Готово', 'Готово']) as download:
            w.queue_button.invoke()
            self.assertIs(w.active, w.jobs[0])
            w.remove_job()
            self.assertEqual(len(w.jobs), 3)
            self.wait()
            self.assertEqual([j.state for j in w.jobs], ['Ошибка', 'Отменено', 'Готово'])
            self.assertEqual(w.jobs[0].error, 'Нет файла')
            self.assertEqual(w.last_folder, self.folder / '3')
            self.assertEqual([call.args[:3] for call in download.call_args_list],
                             [(j.url, j.folder, j.height) for j in w.jobs])
            w.refresh_queue(w.jobs[0])
            w.actions['Повторить'].invoke()
            w.queue_button.invoke()
            self.wait()
            self.assertEqual(download.call_count, 4)
            self.assertEqual(w.last_folder, self.folder / '1')
            self.assertEqual(len(app.load_jobs(w.queue_path)), 1)

    def test_bottom_right(self):
        w = self.win
        for size in ('680x540', '900x680'):
            w.root.geometry(size)
            w.root.update()
            button = w.open_button
            right = button.winfo_rootx() - w.root.winfo_rootx() + button.winfo_width()
            bottom = button.winfo_rooty() - w.root.winfo_rooty() + button.winfo_height()
            self.assertAlmostEqual(w.root.winfo_width() - right, 20, delta=2)
            self.assertAlmostEqual(w.root.winfo_height() - bottom, 20, delta=2)
            self.assertGreater(w.table.winfo_height(), 45)
