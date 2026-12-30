"""Tests for DeskPilot's safety layer.

Run with either:
    python -m pytest tests/
    python -m unittest discover tests
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from safety import (  # noqa: E402
    BLOCKED_APPS,
    is_blocked,
    parse_action_json,
    scale_coords,
    validate_action,
)


class TestValidateAction(unittest.TestCase):
    def test_click_ok(self):
        clean = validate_action({"action": "click", "x": 500, "y": 250})
        self.assertEqual(clean["action"], "click")
        self.assertEqual(clean["x"], 500)
        self.assertEqual(clean["y"], 250)
        self.assertEqual(clean["button"], "left")
        self.assertFalse(clean["double"])

    def test_click_edges_ok(self):
        validate_action({"action": "click", "x": 0, "y": 1000})

    def test_click_out_of_range(self):
        for bad in (-1, 1001, 99999):
            with self.assertRaises(ValueError):
                validate_action({"action": "click", "x": bad, "y": 10})
            with self.assertRaises(ValueError):
                validate_action({"action": "click", "x": 10, "y": bad})

    def test_click_non_integer_coords(self):
        for bad in ("500", 12.5, None, True, [5], {"v": 5}):
            with self.assertRaises(ValueError):
                validate_action({"action": "click", "x": bad, "y": 10})

    def test_click_integral_float_accepted(self):
        clean = validate_action({"action": "click", "x": 500.0, "y": 10.0})
        self.assertEqual(clean["x"], 500)
        self.assertIsInstance(clean["x"], int)

    def test_click_missing_coords(self):
        with self.assertRaises(ValueError):
            validate_action({"action": "click", "x": 10})
        with self.assertRaises(ValueError):
            validate_action({"action": "click"})

    def test_click_bad_button(self):
        with self.assertRaises(ValueError):
            validate_action({"action": "click", "x": 1, "y": 1,
                             "button": "side"})

    def test_unknown_action(self):
        for bad in ("drag", "open_app", "", None, 42):
            with self.assertRaises(ValueError):
                validate_action({"action": bad})

    def test_action_not_a_dict(self):
        for bad in ("click", [1, 2], None, 7):
            with self.assertRaises(ValueError):
                validate_action(bad)

    def test_extra_fields_dropped(self):
        clean = validate_action({
            "action": "click", "x": 1, "y": 2,
            "command": "rm -rf /", "shell": True,
        })
        self.assertNotIn("command", clean)
        self.assertNotIn("shell", clean)

    def test_type_ok(self):
        clean = validate_action({"action": "type", "text": "hello world"})
        self.assertEqual(clean["text"], "hello world")
        self.assertNotIn("x", clean)

    def test_type_with_target(self):
        clean = validate_action({"action": "type", "text": "hi",
                                 "x": 100, "y": 200})
        self.assertEqual((clean["x"], clean["y"]), (100, 200))

    def test_type_empty_or_missing(self):
        with self.assertRaises(ValueError):
            validate_action({"action": "type", "text": ""})
        with self.assertRaises(ValueError):
            validate_action({"action": "type"})

    def test_type_too_long(self):
        with self.assertRaises(ValueError):
            validate_action({"action": "type", "text": "a" * 2001})
        validate_action({"action": "type", "text": "a" * 2000})

    def test_key_named(self):
        clean = validate_action({"action": "key", "keys": "enter"})
        self.assertEqual(clean["keys"], ["enter"])

    def test_key_chord_string(self):
        clean = validate_action({"action": "key", "keys": "ctrl+s"})
        self.assertEqual(clean["keys"], ["ctrl", "s"])

    def test_key_chord_list(self):
        clean = validate_action({"action": "key",
                                 "keys": ["Alt", "Tab"]})
        self.assertEqual(clean["keys"], ["alt", "tab"])

    def test_key_single_char_rejected(self):
        with self.assertRaises(ValueError):
            validate_action({"action": "key", "keys": "a"})

    def test_key_chord_without_modifier_rejected(self):
        with self.assertRaises(ValueError):
            validate_action({"action": "key", "keys": ["a", "b"]})

    def test_key_not_allowed(self):
        with self.assertRaises(ValueError):
            validate_action({"action": "key", "keys": "ctrl+banana"})

    def test_scroll_ok_and_defaults(self):
        clean = validate_action({"action": "scroll"})
        self.assertEqual(clean["direction"], "down")
        self.assertEqual(clean["amount"], 3)

    def test_scroll_bad_values(self):
        with self.assertRaises(ValueError):
            validate_action({"action": "scroll", "direction": "left"})
        with self.assertRaises(ValueError):
            validate_action({"action": "scroll", "amount": 0})
        with self.assertRaises(ValueError):
            validate_action({"action": "scroll", "amount": 999})

    def test_done_and_fail(self):
        clean = validate_action({"action": "done", "message": "saved"})
        self.assertEqual(clean["message"], "saved")
        clean = validate_action({"action": "fail"})
        self.assertEqual(clean["message"], "")

    def test_reason_kept_and_capped(self):
        clean = validate_action({"action": "click", "x": 1, "y": 1,
                                 "reason": "open the file menu"})
        self.assertEqual(clean["reason"], "open the file menu")
        with self.assertRaises(ValueError):
            validate_action({"action": "click", "x": 1, "y": 1,
                             "reason": "x" * 501})


class TestParseActionJson(unittest.TestCase):
    def test_plain_json(self):
        clean = parse_action_json('{"action": "click", "x": 10, "y": 20}')
        self.assertEqual(clean["action"], "click")

    def test_fenced_json(self):
        text = '```json\n{"action": "key", "keys": "enter"}\n```'
        self.assertEqual(parse_action_json(text)["keys"], ["enter"])

    def test_prose_around_json(self):
        text = ('I will click the button now. '
                '{"action": "click", "x": 1, "y": 2} Hope that works!')
        self.assertEqual(parse_action_json(text)["x"], 1)

    def test_braces_inside_strings(self):
        text = '{"action": "type", "text": "use {curly} braces"}'
        self.assertEqual(parse_action_json(text)["text"],
                         "use {curly} braces")

    def test_invalid_action_in_json(self):
        with self.assertRaises(ValueError):
            parse_action_json('{"action": "click", "x": 5000, "y": 2}')

    def test_no_json(self):
        for bad in ("", "   ", "I cannot do that.", "{not json}"):
            with self.assertRaises(ValueError):
                parse_action_json(bad)


class TestScaleCoords(unittest.TestCase):
    def test_corners(self):
        self.assertEqual(scale_coords(0, 0, 1920, 1080), (0, 0))
        self.assertEqual(scale_coords(1000, 1000, 1920, 1080), (1919, 1079))

    def test_center(self):
        px, py = scale_coords(500, 500, 1920, 1080)
        self.assertAlmostEqual(px, 960, delta=1)
        self.assertAlmostEqual(py, 540, delta=1)

    def test_always_on_screen(self):
        for x in range(0, 1001, 37):
            for y in range(0, 1001, 53):
                px, py = scale_coords(x, y, 1366, 768)
                self.assertTrue(0 <= px < 1366)
                self.assertTrue(0 <= py < 768)

    def test_bad_inputs(self):
        with self.assertRaises(ValueError):
            scale_coords(-1, 0, 1920, 1080)
        with self.assertRaises(ValueError):
            scale_coords(0, 1001, 1920, 1080)
        with self.assertRaises(ValueError):
            scale_coords(0, 0, 0, 1080)
        with self.assertRaises(ValueError):
            scale_coords(0, 0, 1920, -5)


class TestBlocklist(unittest.TestCase):
    def test_blocked_titles(self):
        for title in (
            "HDFC Bank - NetBanking",
            "1Password",
            "Bitwarden - Vault",
            "WhatsApp",
            "Settings",
            "Task Manager",
            "User Account Control",
            "Paytm - Google Chrome",
        ):
            self.assertTrue(is_blocked(title), title)

    def test_allowed_titles(self):
        for title in (
            "Untitled - Notepad",
            "Calculator",
            "report.docx - Word",
            "Agentic Research Assistant - Google Chrome",
        ):
            self.assertFalse(is_blocked(title), title)

    def test_empty_title_not_blocked(self):
        self.assertFalse(is_blocked(""))
        self.assertFalse(is_blocked(None))

    def test_blocklist_is_lowercase(self):
        # is_blocked lowercases the title, so entries must be lowercase
        # or they would never match.
        for entry in BLOCKED_APPS:
            self.assertEqual(entry, entry.lower())


if __name__ == "__main__":
    unittest.main()
