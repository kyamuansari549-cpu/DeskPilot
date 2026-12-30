"""v3 tests: screen-tree helpers, target actions, payment-stop."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import screentree
from safety import parse_action_json, payment_stop, validate_action

CONTROLS = [
    {"name": "Save", "type": "Button", "bounds": (900, 500, 1000, 540),
     "center_px": (950, 520), "x": 495, "y": 481, "is_password": False},
    {"name": "[password field]", "type": "Edit",
     "bounds": (800, 300, 1100, 340), "center_px": (950, 320),
     "x": 495, "y": 296, "is_password": True},
    {"name": "Search the web", "type": "Edit",
     "bounds": (100, 50, 700, 90), "center_px": (400, 70),
     "x": 208, "y": 65, "is_password": False},
]


class TestPaymentStop(unittest.TestCase):
    def test_indian_payment_apps_stop(self):
        for title in ("PhonePe - Pay", "Google Pay", "Paytm Wallet",
                      "HDFC Bank NetBanking", "UPI Payment - Chrome",
                      "Bitwarden Password Manager", "1Password"):
            self.assertIsNotNone(payment_stop(title), title)

    def test_normal_windows_pass(self):
        for title in ("Notepad", "Riverbank.docx - Word", "Calculator",
                      "YouTube - Chrome", "", None):
            self.assertIsNone(payment_stop(title), title)


class TestTargetAction(unittest.TestCase):
    def test_click_by_target_without_coords(self):
        action = parse_action_json(
            '{"action": "click", "target": "Save", "reason": "save file"}')
        self.assertEqual(action["target"], "Save")
        self.assertNotIn("x", action)

    def test_click_target_with_fallback_coords(self):
        action = validate_action(
            {"action": "click", "target": "Save", "x": 495, "y": 481})
        self.assertEqual((action["x"], action["y"]), (495, 481))

    def test_click_without_target_still_needs_coords(self):
        with self.assertRaises(ValueError):
            validate_action({"action": "click"})

    def test_type_with_target(self):
        action = validate_action(
            {"action": "type", "target": "Search the web", "text": "hello"})
        self.assertEqual(action["target"], "Search the web")


class TestScreenTreeHelpers(unittest.TestCase):
    def test_find_target_exact_then_substring(self):
        self.assertEqual(screentree.find_target(CONTROLS, "save")["name"],
                         "Save")
        self.assertEqual(
            screentree.find_target(CONTROLS, "search")["name"],
            "Search the web")
        self.assertIsNone(screentree.find_target(CONTROLS, "missing"))
        self.assertIsNone(screentree.find_target(CONTROLS, ""))

    def test_format_for_prompt_masks_password(self):
        text = screentree.format_for_prompt(CONTROLS)
        self.assertIn('"Save"', text)
        self.assertIn("[password field]", text)
        self.assertEqual(screentree.format_for_prompt([]), "")

    def test_read_controls_unavailable_is_empty_not_crash(self):
        # On non-Windows (CI here) or without the package: [].
        if sys.platform != "win32":
            self.assertEqual(screentree.read_controls(), [])
            self.assertEqual(screentree.foreground_title(), "")

    def test_prompt_includes_controls(self):
        prompt = agent._prompt("save the file", [],
                               screentree.format_for_prompt(CONTROLS))
        self.assertIn("On-screen controls", prompt)
        self.assertIn('"target"', prompt)


if __name__ == "__main__":
    unittest.main()
