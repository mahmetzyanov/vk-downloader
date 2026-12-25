"""Проверки без дисплея, запросов к VK и записи видео."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import vk_video as app

URL = 'https://vkvideo.ru/video-123_456'
RUTUBE = 'https://rutube.ru/video/0123456789abcdef0123456789abcdef/'
MIB = 1024 ** 2


class Links(unittest.TestCase):
    def test_direct_links(self):
        for host in ('vk.com', 'vk.ru', 'vkvideo.ru', 'm.vk.com'):
            with self.subTest(host=host):
                app.validate(f'https://{host}/video-123_456')

    def test_invalid_urls_never_start_extraction(self):
        with patch.object(app, 'YoutubeDL') as client:
            for url in (RUTUBE + 'extra', RUTUBE.replace('.ru/', '.ru.example.org/'),
                        'https://rutube.ru/video/123/', 'https://rutube.ru/channel/123/', '', 'https://vk.com/', 'https://vk.com.example.org/video-1_2',
                        'https://vk.ru@example.org/video-1_2', 'file:///video-1_2'):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    app.inspect_video(url)
            client.assert_not_called()


class Video(unittest.TestCase):
    def setUp(self):
        client = patch.object(app, 'YoutubeDL')
        self.client = client.start()
        self.addCleanup(client.stop)
        self.ydl = self.client.return_value.__enter__.return_value

    def inspect(self, formats, live=False):
        self.ydl.extract_info.return_value = dict(formats=formats, is_live=live)
        return app.inspect_video(URL)[1]

    def test_unique_descending_available_heights(self):
        formats = [{'height': 720}, {'height': 1080}, {'height': 720},
                   {'height': 2160, 'has_drm': True}, {'height': 480, 'acodec': 'none'},
                   {'vcodec': 'none', 'acodec': 'none'}]
        self.assertEqual(self.inspect(formats), [1080, 720])
        self.ydl.extract_info.assert_called_once_with(URL, download=False)

    def test_rutube_heights(self):
        url = RUTUBE + '?t=30'
        self.ydl.extract_info.return_value = dict(title='Пример', formats=[{'height': 720}])
        self.assertEqual(app.inspect_video(url), ('Пример', [720]))
        self.ydl.extract_info.assert_called_once_with(url, download=False)

    def test_silent_rutube(self):
        formats = [{'height': h, 'acodec': 'none'} for h in (720, 1080, 720)]
        self.ydl.extract_info.return_value = dict(formats=formats)
        self.assertEqual(app.inspect_video(RUTUBE)[1], [1080, 720])
        formats.append({'height': 360, 'acodec': 'aac'})
        self.assertEqual(app.inspect_video(RUTUBE)[1], [360])

    def test_separate_audio(self):
        self.assertEqual(self.inspect([{'height': 720, 'acodec': 'none'},
                                       {'vcodec': 'none', 'acodec': 'aac'}]), [720])

    def test_live_rejected(self):
        with self.assertRaises(ValueError):
            self.inspect([{'height': 720}], live=True)

    def test_no_video(self):
        with self.assertRaises(ValueError):
            self.inspect([{'vcodec': 'none'}])


class Download(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        for name in ('YoutubeDL', 'shutil.which', 'shutil.disk_usage'):
            patcher = patch('vk_video.' + name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.ydl = app.YoutubeDL.return_value.__enter__.return_value
        self.ydl.extract_info.return_value = {'filesize': MIB}
        self.disk = app.shutil.disk_usage.return_value
        self.disk.free = 500 * MIB
        self.report = Mock()

    def save(self):
        app.download(URL, self.folder, 720, self.report)

    def test_rutube_download(self):
        video = {'height': 480, 'acodec': 'none'}
        self.ydl.extract_info.return_value = dict(video, formats=[video])
        app.download(RUTUBE, self.folder, 480, self.report)
        self.ydl.extract_info.assert_called_once_with(RUTUBE, download=False)
        self.assertEqual(app.YoutubeDL.call_args.args[0]['format'], 'bv[height=480]+ba/b[height=480]/bv[height=480]')
        self.ydl.process_info.assert_called_once_with(self.ydl.extract_info.return_value)

    def test_rutube_never_drops_available_audio(self):
        video = {'height': 720, 'acodec': 'none'}
        self.ydl.extract_info.return_value = dict(video, formats=[video, {'height': 360, 'acodec': 'aac'}])
        with self.assertRaisesRegex(ValueError, 'звук'):
            app.download(RUTUBE, self.folder, 720, self.report)
        self.ydl.process_info.assert_not_called()

    def test_missing_folder(self):
        self.folder /= 'missing'
        with self.assertRaises(ValueError):
            self.save()
        app.YoutubeDL.assert_not_called()

    def test_missing_ffmpeg(self):
        app.shutil.which.return_value = None
        with self.assertRaisesRegex(ValueError, 'FFmpeg'):
            self.save()
        app.YoutubeDL.assert_not_called()

    def test_exact_quality_and_destination(self):
        self.save()
        options = app.YoutubeDL.call_args.args[0]
        self.assertEqual(options['paths']['home'], str(self.folder))
        self.assertEqual(options['format'], 'bv[height=720]+ba/b[height=720]')
        self.assertFalse(options['overwrites'])
        self.ydl.process_info.assert_called_once_with(self.ydl.extract_info.return_value)

    def test_reserve_before_network(self):
        self.disk.free = 99 * MIB
        with self.assertRaises(OSError):
            self.save()
        app.YoutubeDL.assert_not_called()

    def test_space_for_merging(self):
        self.ydl.extract_info.return_value = {
            'requested_formats': [{'filesize': 8 * MIB}, {'filesize_approx': 2 * MIB}]}
        self.disk.free = 120 * MIB - 1
        with self.assertRaises(OSError):
            self.save()
        self.ydl.process_info.assert_not_called()
        self.disk.free += 1
        self.save()
        self.ydl.process_info.assert_called_once()

    def test_progress_and_low_space_during_download(self):
        self.save()
        hook = app.YoutubeDL.call_args.args[0]['progress_hooks'][0]
        hook(dict(status='downloading', downloaded_bytes=1, total_bytes=4))
        self.assertIn('25%', self.report.call_args.args[0].stage)
        self.disk.free = 0
        with self.assertRaises(OSError):
            hook(dict(status='downloading'))
