"""Проверки обновлений с подменой ответов GitHub."""
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import vk_video as app


class UpdateTests(unittest.TestCase):
    def test_versions(self):
        with patch.object(app, 'VERSION', '1.9.0'):
            self.assertTrue(app.update_available('v1.10.0'))
            self.assertFalse(app.update_available('v1.9.0'))
            self.assertFalse(app.update_available('v1.8.99'))
        with patch.object(app, 'VERSION', '1.2.0-rc1'):
            self.assertTrue(app.update_available('v1.2.0'))
            self.assertFalse(app.update_available('v1.1.0'))

    def test_cli(self):
        response = io.BytesIO(b'{"tag_name":"v4.0.0","html_url":"https://example.org"}')
        with patch.object(app, 'tk', None), patch.object(app, 'urlopen', return_value=response) as fetch, \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(app.main(['--check-updates']), 0)
            self.assertEqual(fetch.call_args.args[0].full_url, app.LATEST)
            self.assertEqual(fetch.call_args.kwargs['timeout'], 8)
            self.assertIn(app.RELEASES + '/tag/v4.0.0', output.getvalue())
            self.assertNotIn('example.org', output.getvalue())

    def test_invalid_response(self):
        for payload in (None, {}, {'tag_name': 'v2.0.0/../../other'},
                        {'tag_name': 'v2.0.0', 'draft': True},
                        {'tag_name': 'v2.0.0', 'prerelease': True}):
            with patch.object(app, 'urlopen', return_value=io.BytesIO(json.dumps(payload).encode())):
                with self.assertRaises(ValueError):
                    app.check_updates()

    def test_offline(self):
        with patch.object(app, 'urlopen', side_effect=TimeoutError), redirect_stderr(io.StringIO()) as out:
            self.assertEqual(app.main(['--check-updates']), 1)
            self.assertIn('GitHub', out.getvalue())


@unittest.skipUnless(os.environ.get('DISPLAY') or sys.platform == 'win32', 'Нужен экран')
class UpdateWindowTests(unittest.TestCase):
    def test_opt_in_cache_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'config.json'
            with patch.object(app, 'config_path', return_value=config), \
                    patch.object(app, 'check_updates', side_effect=['v4.0.0', ValueError('Нет сети'), 'v5.0.0']) as fetch:
                first = app.Window(app.tk.Tk())
                try:
                    fetch.assert_not_called()
                    first.updates.auto.set(True)
                    first.updates.maybe_start()
                    self.wait(first)
                    self.assertIn('v4.0.0', first.tabs.tab(first.updates, 'text'))
                finally:
                    first.finish_close()
                second = app.Window(app.tk.Tk())
                try:
                    self.assertTrue(second.updates.auto.get())
                    self.assertEqual(fetch.call_count, 1)
                    second.updates.button.invoke()
                    self.wait(second)
                    self.assertIn('Нет сети', second.updates.message.get())
                    second.updates.last = int(time.time()) - 86401
                    second.updates.maybe_start()
                    self.wait(second)
                    self.assertIn('v5.0.0', second.updates.message.get())
                finally:
                    second.finish_close()
                compact = app.Window(app.tk.Tk(), minimal=True)
                try:
                    self.assertIsNone(compact.updates)
                    self.assertEqual(fetch.call_count, 3)
                finally:
                    compact.finish_close()

    def wait(self, win):
        end = time.monotonic() + 5
        while win.updates.button.instate(['disabled']) and time.monotonic() < end:
            win.root.update()
            time.sleep(0.01)
        self.assertTrue(win.updates.button.instate(['!disabled']))
