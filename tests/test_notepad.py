import unittest
from unittest.mock import Mock, patch

import check_notepad as demo
import unicode_input


class NotepadChecks(unittest.TestCase):
    def test_restrict_proposal(self):
        action = dict(action="type", text=demo.TEXT, x=100, y=100, target="other")
        self.assertEqual(demo.check_proposal(action), dict(action="type", text=demo.TEXT))
        for invalid in [dict(action="click"), dict(action="type", text="different")]:
            with self.assertRaises(RuntimeError):
                demo.check_proposal(invalid)

    @patch("unicode_input.time.sleep")
    def test_guard_stops_next_character(self, sleep):
        guard = Mock(side_effect=[None, RuntimeError("focus lost")])
        send = Mock(return_value=2)
        with self.assertRaises(RuntimeError):
            unicode_input.type_unicode("नम", guard, send)
        sleep.assert_called_once_with(0.08)
        send.assert_called_once()
