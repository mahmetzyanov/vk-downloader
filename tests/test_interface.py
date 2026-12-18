"""Клавиатура и размеры окна без обращений к VK."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import vk_video as app


@unittest.skipUnless(os.environ.get('DISPLAY'), 'Нужен дисплей или Xvfb')
class InterfaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.object(app, 'config_path', return_value=Path(tmp.name) / 'config.json'):
            self.w = app.Window(app.tk.Tk())
        self.addCleanup(self.w.finish_close)
        self.root = self.w.root
        self.root.update()
        self.w.entry.focus_force()
        self.root.update()

    def press(self, key):
        self.root.focus_get().event_generate(f'<{key}>')
        self.root.update()

    def test_navigation_and_help(self):
        w = self.w
        with patch.object(app.messagebox, 'showinfo') as help_dialog:
            self.press('F1')
            self.assertIn('F8', help_dialog.call_args.args[1])
        self.press('Control-f')
        self.assertIs(self.root.focus_get(), w.history.search_entry)
        self.press('Control-l')
        self.assertIs(self.root.focus_get(), w.entry)
        self.assertEqual(w.tabs.select(), str(w.download_tab))

    def test_shortcuts_obey_tab_and_disabled_state(self):
        w = self.w
        for key, button in zip(('F2', 'F5', 'F6', 'F7', 'F8', 'F9', 'F10'),
                               (w.pick, w.save, w.add_button, w.queue_button,
                                w.pause_button, w.cancel_button, w.open_button)):
            action = Mock()
            button.configure(command=action, state='disabled')
            self.press(key)
            action.assert_not_called()
            button.configure(state='normal')
            self.press('Control-f')
            self.press(key)
            action.assert_not_called()
            self.press('Control-l')
            self.press(key)
            action.assert_called_once_with()

    def test_long_messages_and_paths(self):
        w = self.w
        message = 'Ошибка ' * 100 + 'конец'
        w.handle_event('error', message)
        path = '/очень-длинный-путь' * 80
        w.path.set(path)
        w.history.details.set(path)
        for tab, view, value in [(w.download_tab, w.status_view, message),
                                 (w.history, w.history.path_view, path)]:
            w.tabs.select(tab)
            self.root.geometry('680x540')
            self.root.update()
            width = view.winfo_width()
            self.assertIn(value, view.text.get('1.0', 'end-1c'))
            # Tk вычисляет долю прокрутки асинхронно. Проверяем видимость
            # последнего символа до и после прокрутки самого поля.
            self.assertIsNotNone(view.text.bbox('1.0'))
            self.assertIsNone(view.text.bbox('end-2c'))
            view.text.yview_scroll(100, 'pages')
            self.root.update()
            self.assertIsNotNone(view.text.bbox('end-2c'))
            if tab == w.download_tab:
                self.assertGreater(w.table.winfo_height(), 45)
                self.assertEqual(w.folder_entry.get(), path)
            self.root.geometry('960x650')
            self.root.update()
            self.assertGreater(view.winfo_width(), width)
