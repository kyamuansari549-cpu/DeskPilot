"""DeskPilot v2 tests: providers, fallback, retry, approval policy."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import agent  # noqa: E402
from safety import needs_approval  # noqa: E402

PNG = b"\x89PNG fake"
CLICK_JSON = '{"action": "click", "x": 10, "y": 20, "reason": "open it"}'


class TestNeedsApproval(unittest.TestCase):
    def test_normal_actions_no_approval(self):
        self.assertFalse(needs_approval(
            {"action": "click", "x": 1, "y": 2, "reason": "open Notepad"},
            "open Notepad and type hello"))
        self.assertFalse(needs_approval(
            {"action": "type", "text": "hello world"}, "type hello"))
        self.assertFalse(needs_approval(
            {"action": "key", "keys": ["enter"]}, "press enter"))
        self.assertFalse(needs_approval({"action": "done"}, "anything"))

    def test_dangerous_needs_approval(self):
        for action, task in [
            ({"action": "click", "x": 1, "y": 2,
              "reason": "click Delete button"}, "clean downloads"),
            ({"action": "type", "text": "my password is x"}, "login"),
            ({"action": "click", "x": 1, "y": 2,
              "reason": "pay now"}, "buy it"),
            ({"action": "key", "keys": ["delete"]}, "remove file"),
            ({"action": "key", "keys": ["alt", "f4"]}, "close window"),
            ({"action": "click", "x": 1, "y": 2,
              "reason": "shutdown the pc"}, "shutdown"),
            ({"action": "click", "x": 1, "y": 2,
              "reason": "open bank site"}, "check balance"),
        ]:
            self.assertTrue(needs_approval(action, task), (action, task))


class TestProviders(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {}, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_provider_order(self):
        os.environ["PROVIDER"] = "cloudflare"
        self.assertEqual(agent.provider_order(), ["cloudflare"])
        os.environ["PROVIDER"] = "auto"
        os.environ["GEMINI_API_KEY"] = "k"
        self.assertEqual(agent.provider_order(), ["gemini", "cloudflare"])
        del os.environ["GEMINI_API_KEY"]
        os.environ["CLOUDFLARE_API_TOKEN"] = "t"
        self.assertEqual(agent.provider_order(), ["cloudflare", "gemini"])

    def test_cloudflare_request_shape(self):
        os.environ.update(CLOUDFLARE_ACCOUNT_ID="acc123",
                          CLOUDFLARE_API_TOKEN="tok")
        seen = {}

        def fake_post(url, body, headers):
            seen.update(url=url, body=body, headers=headers)
            return {"result": {"response": CLICK_JSON}, "success": True}

        with mock.patch.object(agent, "_post", fake_post):
            action = agent.ask_cloudflare("task", [], PNG)
        self.assertEqual(action["action"], "click")
        self.assertIn("/accounts/acc123/ai/run/@cf/meta/"
                      "llama-3.2-11b-vision-instruct", seen["url"])
        self.assertTrue(seen["body"]["image"].startswith(
            "data:image/png;base64,"))
        self.assertEqual(seen["headers"]["Authorization"], "Bearer tok")
        self.assertEqual(seen["body"]["messages"][1]["role"], "user")

    def test_gemini_request_shape(self):
        os.environ["GEMINI_API_KEY"] = "k"

        def fake_post(url, body, headers):
            self.assertIn("gemini-3.5-flash-lite:generateContent", url)
            return {"candidates": [{"content": {"parts": [
                {"text": CLICK_JSON}]}}]}

        with mock.patch.object(agent, "_post", fake_post):
            self.assertEqual(agent.ask_gemini("t", [], PNG)["x"], 10)

    def test_retry_then_success(self):
        calls = {"n": 0}

        def flaky(task, history, png):
            calls["n"] += 1
            if calls["n"] < 3:
                raise agent.ModelError("busy", status=503)
            return {"action": "done"}

        with mock.patch.dict(agent.PROVIDERS, {"gemini": flaky}):
            os.environ["PROVIDER"] = "gemini"
            out = agent.ask_model("t", [], PNG, sleep=lambda s: None)
        self.assertEqual(out["action"], "done")
        self.assertEqual(calls["n"], 3)

    def test_auto_fallback_to_cloudflare(self):
        def busy(task, history, png):
            raise agent.ModelError("busy", status=429)

        def ok(task, history, png):
            return {"action": "done"}

        os.environ.update(PROVIDER="auto", GEMINI_API_KEY="k")
        with mock.patch.dict(agent.PROVIDERS,
                             {"gemini": busy, "cloudflare": ok}):
            out = agent.ask_model("t", [], PNG, sleep=lambda s: None)
        self.assertEqual(out["action"], "done")

    def test_no_fallback_on_auth_error(self):
        def bad(task, history, png):
            raise agent.ModelError("HTTP 401", status=401)

        def ok(task, history, png):  # must not be reached
            raise AssertionError("fallback should not run")

        os.environ.update(PROVIDER="auto", GEMINI_API_KEY="k")
        with mock.patch.dict(agent.PROVIDERS,
                             {"gemini": bad, "cloudflare": ok}):
            with self.assertRaises(agent.ModelError):
                agent.ask_model("t", [], PNG, sleep=lambda s: None)


if __name__ == "__main__":
    unittest.main()
