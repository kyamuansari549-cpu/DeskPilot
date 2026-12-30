import sys
import threading
import unittest
from unittest.mock import Mock, patch

import navigation as nav


class Navigation(unittest.TestCase):
    def test_voice_commands(self):
        for command in ["Open Notepad and type Hello", "notepad kholo aur likho Hello",
                        "नोटपैड खोलो और लिखो Hello", "Notepad में लिखो Hello"]:
            self.assertEqual(nav.extract_text(command), "Hello")
        self.assertIsNone(nav.extract_text("open calculator"))

    def test_click_bounds(self):
        rect = Mock(left=70, top=20)
        rect.width.return_value = 800
        rect.height.return_value = 500
        action = dict(action="click", x=500, y=500)
        self.assertEqual(nav.click_point(action, rect), (470, 270))
        for update in [dict(x=0), dict(button="right"), dict(double=True),
                       dict(target="Other"), dict(reason="Delete"), dict(action="key")]:
            with self.assertRaises(RuntimeError):
                nav.click_point({**action, **update}, rect)

    @patch("navigation.subprocess.run")
    def test_reject_extra_launch_fields(self, call):
        call.return_value.stdout = b'{"action":"open_notepad","args":"other"}'
        with self.assertRaises(RuntimeError):
            nav.launch_decision()

    @patch.dict(sys.modules, {"uiautomation": Mock()})
    @patch("navigation.launch_decision")
    @patch("check_notepad.run")
    def test_cancel_during_launch(self, launch, decide):
        stop = threading.Event()
        decide.side_effect = stop.set
        with self.assertRaises(RuntimeError):
            nav.run_note("Hello", Mock(), stop, None)
        launch.assert_not_called()

    @patch.dict(sys.modules, {"uiautomation": Mock()})
    @patch("navigation.launch_decision")
    def test_sensitive_text_and_pause(self, decide):
        for text in ["password", "hello\nworld", "x"*501]:
            with self.assertRaises(RuntimeError):
                nav.run_note(text, Mock(), None, None)
        with self.assertRaises(RuntimeError):
            nav.run_note("hello", Mock(), None, Mock(active=True, generation=1))
        decide.assert_not_called()
