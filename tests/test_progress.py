import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import vk_video as app


class ProgressTests(unittest.TestCase):
    def test_video_with_speed_and_eta(self):
        update = app.download_progress(dict(
            downloaded_bytes=2_000_000, total_bytes=8_000_000, speed=1_500_000,
            eta=3661, info_dict={'acodec': 'none'}))
        self.assertEqual(update.percent, 25)
        self.assertEqual(update.stage, 'Видео · 25%')
        self.assertIn('2.0 МБ из 8.0 МБ', update.details)
        self.assertIn('1.5 МБ/с', update.details)
        self.assertIn('1:01:01', update.details)

    def test_unknown_total_and_missing_metrics(self):
        update = app.download_progress(dict(downloaded_bytes=2300, speed=None, eta=None))
        self.assertIsNone(update.percent)
        self.assertNotIn('%', update.stage)
        self.assertEqual(update.details, '2.3 КБ')

    def test_audio_estimate_is_bounded(self):
        update = app.download_progress(dict(
            info_dict={'vcodec': 'none'}, downloaded_bytes=810, total_bytes_estimate=800))
        self.assertEqual(update.stage, 'Аудио · ≈100%')
        self.assertEqual(update.percent, 100)
        self.assertEqual(update.details, '810 Б из ≈800 Б')

    def test_exact_overrides_estimate(self):
        update = app.download_progress(dict(
            downloaded_bytes=999, total_bytes=1000, total_bytes_estimate=2000, eta=0))
        self.assertEqual(update.stage, 'Видео со звуком · 99%')
        self.assertIn('00:00', update.details)

    def test_merge_hook(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, 'YoutubeDL') as client, \
                patch.object(app.shutil, 'which', return_value='ffmpeg'):
            client.return_value.__enter__.return_value.extract_info.return_value = {}
            events = []
            app.download('https://vk.ru/video-123_456', Path(tmp), 720, events.append)
            hook = client.call_args.args[0]['postprocessor_hooks'][0]
            hook(dict(status='started', postprocessor='MoveFiles'))
            self.assertFalse(events)
            hook(dict(status='started', postprocessor='Merger'))
            self.assertIn('Объединение', events[-1].stage)
            self.assertIsNone(events[-1].percent)

    @unittest.skipUnless(os.environ.get('DISPLAY'), 'Нужен дисплей или Xvfb')
    def test_bar_transitions(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, XDG_CONFIG_HOME=tmp):
            window = app.Window(app.tk.Tk())
            try:
                window.root.update()
                window.handle_event('status', app.Progress('Видео', 42, '42 МБ'))
                self.assertEqual(window.bar['value'], 42)
                self.assertEqual(window.details.get(), '42 МБ')
                window.handle_event('status', app.Progress('Аудио'))
                self.assertEqual(str(window.bar['mode']), 'indeterminate')
                window.handle_event('error', 'Нет места')
                self.assertEqual(str(window.bar['mode']), 'determinate')
                self.assertEqual(window.bar['value'], 0)
                self.assertIn('Нет места', window.status.get())
                window.handle_event('save', 'Готово')
                self.assertEqual(window.bar['value'], 100)
                self.assertEqual(window.details.get(), '')
                window.changed()
                self.assertEqual(window.bar['value'], 0)
            finally:
                window.close()
