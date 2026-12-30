"""DeskPilot v2 - a small Windows computer-use agent.

Loop: screenshot -> vision model -> one JSON action -> safety check
      -> execute (approval only for dangerous/money/credential actions).

Providers (.env PROVIDER=gemini|cloudflare|auto):
- gemini:     Google Gemini vision (GEMINI_API_KEY)
- cloudflare: Cloudflare Workers AI vision (CLOUDFLARE_ACCOUNT_ID +
              CLOUDFLARE_API_TOKEN)
- auto:       Gemini first; on 429/503 (after retries) fall back to
              Cloudflare. If Gemini has no key, Cloudflare is primary
              and Gemini is the fallback.

Usage: python agent.py "open Notepad and write hello"

UI use:
    from agent import run
    run(task, on_step=cb, approve=cb, stop_event=threading.Event())
    on_step(event: dict)  - {"type": "step"|"done"|"error"|"log", ...}
    approve(action, description) -> bool  (only called when needed)

Safety:
- Blocklisted apps (banking, password managers, messengers) refused.
- Normal actions run without approval; dangerous ones ask first.
- Emergency stop: mouse to a screen corner (pyautogui failsafe),
  Ctrl+C in the terminal, or stop_event.set() from the UI.
"""

from __future__ import annotations

import base64
import os
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import httpx
except ImportError:
    httpx = None

try:
    import mss
    import mss.tools
    import pyautogui
except ImportError:  # allow importing this module for tests without GUI deps
    mss = None
    pyautogui = None

from safety import is_blocked, needs_approval, parse_action_json, payment_stop
from screentree import find_target, format_for_prompt, foreground_title, read_controls

MAX_STEPS = 20
RETRY_STATUSES = {429, 503}
MAX_RETRIES = 2            # extra attempts per provider on 429/503
RETRY_DELAYS = (2.0, 5.0)  # seconds before retry 1 and 2
LOG_DIR = Path(__file__).parent / "logs"

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_CLOUDFLARE_MODEL = "@cf/meta/llama-3.2-11b-vision-instruct"

SYSTEM_PROMPT = """You control a Windows desktop. You see a screenshot and a task.
Reply with STRICT JSON only, no markdown, no extra text:
{"action": "click|type|key|scroll|done|fail",
 "x": 0-1000, "y": 0-1000,
 "target": "exact control name from the list below (click/type, optional)",
 "text": "text to type (type action only)",
 "keys": ["ctrl", "s"],
 "reason": "one short sentence"}

Rules:
- Coordinates are normalized: x,y in 0-1000 across the whole screen.
- If an on-screen controls list is given, prefer "target" with the
  control's exact name for click/type; x,y then act as fallback.
- One action per reply. Prefer clicking visible UI over keyboard shortcuts.
- For "type", click the target field first in an earlier step.
- Use "done" only when the screenshot shows the task is complete.
- Use "fail" if the task is impossible or the screen is blocked.
- Never interact with banking, password, or payment apps.
"""


class ModelError(RuntimeError):
    """Model call failed; status is the HTTP status if there was one."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def load_env() -> None:
    """Minimal .env loader (KEY=VALUE lines next to this file)."""
    env_file = Path(__file__).parent / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def screenshot_png() -> bytes:
    with mss.mss() as sct:
        shot = sct.grab(sct.monitors[1])  # primary monitor
        return mss.tools.to_png(shot.rgb, shot.size)


def _prompt(task: str, history: list[str], controls_text: str = "") -> str:
    parts = [SYSTEM_PROMPT, f"Task: {task}",
             f"Steps done so far: {history if history else 'none'}"]
    if controls_text:
        parts.append(controls_text)
    parts.append("What is the next single action?")
    return "\n".join(parts)


def _post(url: str, body: dict, headers: dict) -> dict:
    """POST JSON, return parsed JSON. Raises ModelError with status."""
    if httpx is None:
        raise ModelError("httpx missing - run: pip install -r requirements.txt")
    try:
        resp = httpx.post(url, json=body, headers=headers, timeout=60)
    except Exception as exc:  # network error etc.
        raise ModelError(f"request failed: {exc}") from exc
    if resp.status_code >= 400:
        raise ModelError(
            f"HTTP {resp.status_code} from {url.split('/')[2]}: "
            f"{resp.text[:200]}",
            status=resp.status_code,
        )
    return resp.json()


def ask_gemini(task: str, history: list[str], png: bytes,
               controls_text: str = "") -> dict:
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        raise ModelError("GEMINI_API_KEY missing in .env")
    model = os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    body = {
        "contents": [{
            "parts": [
                {"text": _prompt(task, history, controls_text)},
                {"inline_data": {
                    "mime_type": "image/png",
                    "data": base64.b64encode(png).decode(),
                }},
            ]
        }],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    url = (f"https://generativelanguage.googleapis.com/v1beta/"
           f"models/{model}:generateContent")
    data = _post(url, body, {"x-goog-api-key": api_key})
    try:
        text = data["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ModelError(f"unexpected Gemini response: {str(data)[:200]}") from exc
    return parse_action(text)


def ask_cloudflare(task: str, history: list[str], png: bytes,
                   controls_text: str = "") -> dict:
    account_id = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "")
    if not account_id or not token:
        raise ModelError(
            "CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_API_TOKEN missing in .env")
    model = os.environ.get("CLOUDFLARE_MODEL", DEFAULT_CLOUDFLARE_MODEL)
    # Workers AI vision format (verified against Cloudflare docs):
    # messages + top-level image as a base64 data URI.
    body = {
        "messages": [
            {"role": "system", "content": "You reply with strict JSON only."},
            {"role": "user", "content": _prompt(task, history, controls_text)},
        ],
        "image": "data:image/png;base64," + base64.b64encode(png).decode(),
        "max_tokens": 512,
    }
    url = (f"https://api.cloudflare.com/client/v4/accounts/"
           f"{account_id}/ai/run/{model}")
    data = _post(url, body, {"Authorization": f"Bearer {token}"})
    # REST wrapper: {"result": {"response": "..."}, "success": true, ...}
    result = data.get("result", data) if isinstance(data, dict) else {}
    text = result.get("response") if isinstance(result, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise ModelError(
            f"unexpected Cloudflare response: {str(data)[:200]}")
    return parse_action(text)


def ask_muse(task, history, png, controls_text=""):
    import muse_provider
    try:
        reply = muse_provider.request(_prompt(task, history, controls_text), png)
    except Exception as exc:
        raise ModelError("Muse unavailable. Check musegadget pairing in Linux/WSL.") from exc
    return parse_action(reply)


PROVIDERS = {"gemini": ask_gemini, "cloudflare": ask_cloudflare, "muse": ask_muse}


def provider_order() -> list[str]:
    """Which providers to try, in order, from PROVIDER in .env."""
    choice = os.environ.get("PROVIDER", "auto").strip().lower()
    if choice != "auto" and choice not in PROVIDERS:
        raise ModelError("Unknown PROVIDER. Check .env before sharing screenshots.")
    if choice in PROVIDERS:
        return [choice]
    # auto: Gemini first if it has a key, else Cloudflare first.
    if os.environ.get("GEMINI_API_KEY"):
        return ["gemini", "cloudflare"]
    if os.environ.get("CLOUDFLARE_API_TOKEN"):
        return ["cloudflare", "gemini"]
    return ["gemini", "cloudflare"]  # will error with a clear message


def _ask_with_retry(provider: str, task, history, png,
                    controls_text="", sleep=time.sleep):
    fn = PROVIDERS[provider]
    last: ModelError | None = None
    for attempt in range(MAX_RETRIES + 1):
        try:
            import inspect
            if len(inspect.signature(fn).parameters) >= 4:
                return fn(task, history, png, controls_text)
            return fn(task, history, png)  # older 3-arg provider
        except ModelError as exc:
            last = exc
            if exc.status not in RETRY_STATUSES or attempt == MAX_RETRIES:
                raise
            sleep(RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)])
    raise last  # pragma: no cover


def ask_model(task: str, history: list[str], png: bytes,
              controls_text: str = "", sleep=time.sleep) -> dict:
    """Ask the configured provider(s); auto falls back on 429/503."""
    order = provider_order()
    errors: list[str] = []
    for provider in order:
        try:
            return _ask_with_retry(provider, task, history, png,
                                   controls_text, sleep=sleep)
        except ModelError as exc:
            errors.append(f"{provider}: {exc}")
            # Only fall back for overload/rate-limit, or when the
            # provider simply is not configured. Other errors (bad
            # request, auth) would fail the same way everywhere.
            if exc.status not in RETRY_STATUSES and "missing" not in str(exc):
                break
    raise ModelError(" | ".join(errors))


def parse_action(text: str) -> dict:
    """Parse and strictly validate one model action via safety.py."""
    return parse_action_json(text)


def describe(action: dict) -> str:
    kind = action["action"]
    if kind == "click":
        if action.get("target"):
            return f"click {action['target']!r}"
        return f"click at ({action['x']}, {action['y']})"
    if kind == "type":
        return f"type {action['text']!r}"
    if kind == "key":
        return f"press {'+'.join(action['keys'])}"
    if kind == "scroll":
        return f"scroll at ({action.get('x')}, {action.get('y')})"
    return kind


def execute(action: dict, controls: list[dict] | None = None, *, input_guard=None) -> None:
    width, height = pyautogui.size()
    kind = action["action"]

    def click_point() -> tuple[float, float]:
        # Named control from the screen tree beats guessed pixels.
        target = action.get("target")
        if target:
            found = find_target(controls or [], target)
            if found:
                return found["center_px"]
        if "x" in action and "y" in action:
            return (action["x"] / 1000 * width, action["y"] / 1000 * height)
        raise RuntimeError(f"target {target!r} not found on screen")

    if kind == "click":
        pyautogui.click(*click_point(), button=action.get("button", "left"),
                         clicks=2 if action.get("double") else 1)
    elif kind == "type":
        if action.get("target") or ("x" in action and "y" in action):
            pyautogui.click(*click_point())
            time.sleep(0.3)
        if os.name == 'nt' and (input_guard or not action["text"].isascii()):
            from unicode_input import type_unicode
            type_unicode(action["text"], input_guard or pyautogui.failSafeCheck)
        else:
            pyautogui.typewrite(action["text"], interval=0.02)
    elif kind == "key":
        pyautogui.hotkey(*action["keys"])
    elif kind == "scroll":
        x = (action.get("x") or 500) / 1000 * width
        y = (action.get("y") or 500) / 1000 * height
        pyautogui.moveTo(x, y)
        amount = action.get("amount", 3) * 200
        pyautogui.scroll(amount if action.get("direction") == "up" else -amount)


def _terminal_approve(action: dict, description: str) -> bool:
    print(f"⚠ Approval needed: {description} - {action.get('reason', '')}")
    choice = input("Approve? [y]es / [n]o: ").strip().lower()
    return choice in ("y", "yes")


def run(task: str, on_step=None, approve=None, stop_event=None, pause=None) -> int:
    """Run one task. Returns 0 on success, 1 otherwise.

    on_step(event): called with dicts like
        {"type": "log", "message": str}
        {"type": "step", "step": n, "action": dict, "description": str}
        {"type": "done"} / {"type": "error", "message": str}
    approve(action, description) -> bool: only called for dangerous
        actions; defaults to a terminal prompt.
    stop_event: threading.Event; set it to stop between steps.
    """
    def emit(event: dict) -> None:
        if on_step is not None:
            try:
                on_step(event)
            except Exception:
                pass  # UI callback must never break the loop

    if mss is None or pyautogui is None:
        print("Missing deps. Run: pip install -r requirements.txt")
        emit({"type": "error", "message": "missing dependencies"})
        return 1
    if is_blocked(task):
        msg = "Refused: task touches a blocklisted app/category."
        print(msg)
        emit({"type": "error", "message": msg})
        return 1
    load_env()
    pyautogui.FAILSAFE = True  # mouse to a corner = emergency stop
    if os.name == "nt" and os.getenv("PROVIDER", "").strip().lower() == "muse":
        from navigation import extract_text, run_note
        note = extract_text(task)
        if note is not None:
            try:
                run_note(note, emit, stop_event, pause)
                return 0
            except Exception as exc:
                message = str(exc) if isinstance(exc, RuntimeError) else "Notepad or Muse unavailable. Check the editor."
                emit({"type": "error", "message": message})
                return 1
    LOG_DIR.mkdir(exist_ok=True)
    log_path = LOG_DIR / f"run-{datetime.now():%Y%m%d-%H%M%S}.log"
    history: list[str] = []
    approve_fn = approve or _terminal_approve

    def log(line: str) -> None:
        if os.getenv("DESKPILOT_LOGS") != "1":
            return
        print(line)
        emit({"type": "log", "message": line})
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    log(f"Task: {task}")
    log("Emergency stop: mouse to a screen corner, or Ctrl+C here.")
    for step in range(1, MAX_STEPS + 1):
        generation = 0
        if pause:
            while pause.active and not (stop_event and stop_event.is_set()):
                time.sleep(0.05)
            generation = pause.generation
        if stop_event is not None and stop_event.is_set():
            log("Stopped by user.")
            emit({"type": "error", "message": "stopped by user"})
            return 1
        stop_word = payment_stop(foreground_title())
        if stop_word:
            msg = (f"Payment-stop: '{stop_word}' window saamne hai - "
                   "DeskPilot suraksha ke liye ruk gaya. Wo window band "
                   "karke dobara chalaiye.")
            log(msg)
            emit({"type": "error", "message": msg})
            return 1
        controls = read_controls()
        try:
            if pause and (pause.active or generation != pause.generation):
                continue
            png = screenshot_png()
            if pause and (pause.active or generation != pause.generation):
                continue
            action = ask_model(task, history, png,
                               format_for_prompt(controls))
        except Exception as exc:  # noqa: BLE001 - report and stop cleanly
            if isinstance(exc, (ModelError, ConnectionError, TimeoutError)):
                msg = 'Provider failed. Check connection and desktop before starting a new task.'
                log(msg)
                emit({"type": "error", "message": msg})
                return 1
            log(f"Step {step}: model error: {exc}")
            emit({"type": "error", "message": str(exc)})
            return 1
        if stop_event is not None and stop_event.is_set():
            emit({"type": "error", "message": "stopped by user"})
            return 1
        if pause and (pause.active or generation != pause.generation):
            continue
        description = describe(action)
        log(f"Step {step}: {description} - {action.get('reason', '')}")
        emit({"type": "step", "step": step, "action": action,
              "description": description})
        if action["action"] == "done":
            log("Done.")
            emit({"type": "done"})
            return 0
        if action["action"] == "fail":
            log("Model says task cannot be completed.")
            emit({"type": "error", "message": "model says task cannot be completed"})
            return 1
        if is_blocked(action.get("reason", "") + " " + action.get("text", "")):
            log("Refused: action touches a blocklisted app/category.")
            emit({"type": "error", "message": "blocklisted action refused"})
            return 1
        if needs_approval(action, task):
            if not approve_fn(action, description):
                log("Stopped by user (approval denied).")
                emit({"type": "error", "message": "approval denied"})
                return 1
        stop_word = payment_stop(foreground_title())
        if stop_word:
            msg = (f"Payment-stop: '{stop_word}' window saamne aa gayi - "
                   "DeskPilot suraksha ke liye ruk gaya.")
            log(msg)
            emit({"type": "error", "message": msg})
            return 1
        try:
            if stop_event is not None and stop_event.is_set():
                emit({"type": "error", "message": "stopped by user"})
                return 1
            if pause and (pause.active or generation != pause.generation):
                continue
            if os.name == "nt" and action["action"] == "type" and not action["text"].isascii():
                def guard_input():
                    pyautogui.failSafeCheck()
                    if (stop_event is not None and stop_event.is_set()) or (
                            pause and (pause.active or generation != pause.generation)):
                        raise RuntimeError("Typing interrupted. Check partial text before restarting.")
                execute(action, controls, input_guard=guard_input)
            else:
                execute(action, controls)
        except Exception as exc:  # noqa: BLE001 - failsafe lands here too
            log(f"Action failed (failsafe?): {exc}")
            emit({"type": "error", "message": str(exc)})
            return 1
        history.append(description)
        if stop_event is None:
            time.sleep(1.0)
        else:
            stop_event.wait(1.0)
    log(f"Stopped: {MAX_STEPS} step limit reached.")
    emit({"type": "error", "message": "step limit reached"})
    return 1


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print('Usage: python agent.py "your task"')
        raise SystemExit(2)
    raise SystemExit(run(" ".join(sys.argv[1:])))
