"""Safety layer for DeskPilot.

Everything the vision model proposes passes through here before it can
touch the mouse or keyboard:

- ``is_blocked`` refuses to act while a sensitive app is in focus
  (banking, password managers, messaging, system settings, ...).
- ``validate_action`` checks one proposed action dict and returns a
  clean dict containing only known, in-range fields. Anything malformed
  raises ``ValueError`` and must never be executed.
- ``parse_action_json`` extracts the JSON object from raw model text
  (models like to wrap it in prose or code fences) and validates it.
- ``scale_coords`` converts the model's 0-1000 coordinate space to real
  screen pixels, so the model never needs to know the resolution.

Coordinates are always integers in the range 0-1000 on both axes.
"""

from __future__ import annotations

import json
import re

# Substrings matched (case-insensitively) against the foreground window
# title. If any of these appear, DeskPilot refuses to act. This is a
# seatbelt, not a vault: titles can be spoofed, so approval prompts and
# the emergency stop still matter.
BLOCKED_APPS: list[str] = [
    # Banking / payments
    "bank",
    "netbanking",
    "upi",
    "paytm",
    "phonepe",
    "google pay",
    "gpay",
    "paypal",
    "razorpay",
    "wallet",
    # Password managers / credential prompts
    "1password",
    "bitwarden",
    "lastpass",
    "keepass",
    "dashlane",
    "nordpass",
    "password manager",
    "credential manager",
    "windows security",
    "user account control",
    # Private messaging
    "whatsapp",
    "telegram",
    "signal",
    "messenger",
    # System surfaces where a stray click can do real damage
    "settings",
    "task manager",
    "control panel",
    "registry editor",
    "command prompt",
    "powershell",
    "terminal",
]

VALID_ACTIONS = {"click", "type", "key", "scroll", "done", "fail"}

MAX_TEXT_LEN = 2000
MAX_MESSAGE_LEN = 500
MAX_REASON_LEN = 500
MAX_SCROLL_AMOUNT = 10

# Keys the model may press. Single printable characters are allowed via
# the "type" action instead; "key" is for named keys and shortcuts.
ALLOWED_KEYS = {
    "enter", "tab", "esc", "escape", "space", "backspace", "delete",
    "home", "end", "pageup", "pagedown", "up", "down", "left", "right",
    "ctrl", "alt", "shift", "win",
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10",
    "f11", "f12",
    # Letters/digits are allowed only as part of a shortcut chord
    # (e.g. ctrl+s); validate_action enforces that.
    *list("abcdefghijklmnopqrstuvwxyz0123456789"),
}

_MODIFIERS = {"ctrl", "alt", "shift", "win"}


def is_blocked(window_title: str | None) -> bool:
    """Return True if the foreground window looks like a blocked app."""
    if not window_title:
        return False
    title = window_title.lower()
    return any(blocked in title for blocked in BLOCKED_APPS)


# --- Payment-stop (v3) ----------------------------------------------------
# Idea borrowed from MuseDive for Android (Apache-2.0, see NOTICE): it
# disables itself when a payment app (PayPay) opens. DeskPilot checks
# the foreground window title before every step and stops itself when a
# banking / payment / password-manager window is in front - with the
# Indian apps included, which MuseDive's list does not cover.

PAYMENT_STOP_WORDS = [
    "gpay", "google pay", "phonepe", "paytm", "netbanking",
    "password manager", "1password", "bitwarden", "lastpass",
    "keepass", "dashlane", "nordpass", "credential manager",
    "paypal", "razorpay",
]
# Short words matched on word boundaries so e.g. "Riverbank.docx" or
# "setupi" do not stop DeskPilot by accident.
_PAYMENT_STOP_BOUNDED = ["bank", "upi", "wallet"]


def payment_stop(window_title: str | None) -> str | None:
    """Matched word if DeskPilot must stop for this window, else None."""
    if not window_title:
        return None
    title = window_title.lower()
    for word in PAYMENT_STOP_WORDS:
        if word in title:
            return word
    for word in _PAYMENT_STOP_BOUNDED:
        if re.search(rf"\b{re.escape(word)}\b", title):
            return word
    return None


def _clean_coord(value: object, name: str) -> int:
    # bool is a subclass of int; True/False are never valid coordinates.
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer 0-1000, got {value!r}")
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"{name} must be an integer 0-1000, got {value!r}")
        value = int(value)
    if not isinstance(value, int):
        raise ValueError(f"{name} must be an integer 0-1000, got {value!r}")
    if not 0 <= value <= 1000:
        raise ValueError(f"{name} out of range 0-1000: {value}")
    return value


def _clean_text(value: object, name: str, max_len: int, *, required: bool) -> str | None:
    if value is None:
        if required:
            raise ValueError(f"{name} is required")
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string, got {type(value).__name__}")
    if required and not value:
        raise ValueError(f"{name} must not be empty")
    if len(value) > max_len:
        raise ValueError(f"{name} too long: {len(value)} chars (max {max_len})")
    return value


def _clean_keys(value: object) -> list[str]:
    if isinstance(value, str):
        # Accept "ctrl+s" or a single named key like "enter".
        keys = [part.strip().lower() for part in value.split("+") if part.strip()]
    elif isinstance(value, list):
        keys = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError(f"key entries must be strings, got {item!r}")
            keys.append(item.strip().lower())
    else:
        raise ValueError("key action needs 'keys' as a string or list of strings")

    if not keys:
        raise ValueError("key action needs at least one key")
    if len(keys) > 4:
        raise ValueError(f"too many keys in one chord: {keys}")

    for key in keys:
        if key not in ALLOWED_KEYS:
            raise ValueError(f"key not allowed: {key!r}")

    # A bare letter/digit is typing, not a shortcut; force it through
    # the "type" action so it stays visible in the approval prompt.
    if len(keys) == 1 and len(keys[0]) == 1:
        raise ValueError("single character keys must use the 'type' action")
    # Chords must contain a modifier (ctrl+s, alt+tab, ...).
    if len(keys) > 1 and not any(key in _MODIFIERS for key in keys):
        raise ValueError(f"key chord needs a modifier (ctrl/alt/shift/win): {keys}")
    return keys


def validate_action(action: object) -> dict:
    """Validate one proposed action and return a clean copy.

    The clean dict contains only known fields for that action type, so
    extra keys smuggled in by the model are dropped. Raises ValueError
    for anything malformed; callers must not execute on error.
    """
    if not isinstance(action, dict):
        raise ValueError(f"action must be a dict, got {type(action).__name__}")

    kind = action.get("action")
    if not isinstance(kind, str) or kind.lower() not in VALID_ACTIONS:
        raise ValueError(f"unknown action: {kind!r}")
    kind = kind.lower()

    clean: dict = {"action": kind}

    reason = _clean_text(action.get("reason"), "reason", MAX_REASON_LEN,
                         required=False)
    if reason:
        clean["reason"] = reason

    if kind == "click":
        # v3: the model may name a control from the screen-tree list
        # ("target") instead of coordinates; execute() then clicks the
        # middle of that real control. Coordinates stay as fallback.
        target = _clean_text(action.get("target"), "target", 200,
                             required=False)
        if target:
            clean["target"] = target
        if "x" in action or "y" in action or not target:
            clean["x"] = _clean_coord(action.get("x"), "x")
            clean["y"] = _clean_coord(action.get("y"), "y")
        button = action.get("button", "left")
        if button not in ("left", "right", "middle"):
            raise ValueError(f"button must be left/right/middle, got {button!r}")
        clean["button"] = button
        double = action.get("double", False)
        if not isinstance(double, bool):
            raise ValueError(f"double must be a bool, got {double!r}")
        clean["double"] = double

    elif kind == "type":
        clean["text"] = _clean_text(action.get("text"), "text",
                                     MAX_TEXT_LEN, required=True)
        target = _clean_text(action.get("target"), "target", 200,
                             required=False)
        if target:
            clean["target"] = target
        # Optional click target: focus a field before typing.
        if "x" in action or "y" in action:
            clean["x"] = _clean_coord(action.get("x"), "x")
            clean["y"] = _clean_coord(action.get("y"), "y")

    elif kind == "key":
        clean["keys"] = _clean_keys(action.get("keys", action.get("key")))

    elif kind == "scroll":
        # "text" is accepted as an alias: some prompts emit the scroll
        # direction there instead of a dedicated field.
        direction = action.get("direction") or action.get("text") or "down"
        if direction not in ("up", "down"):
            raise ValueError(f"direction must be up/down, got {direction!r}")
        clean["direction"] = direction
        amount = action.get("amount", 3)
        if isinstance(amount, bool) or not isinstance(amount, int):
            raise ValueError(f"amount must be an integer, got {amount!r}")
        if not 1 <= amount <= MAX_SCROLL_AMOUNT:
            raise ValueError(
                f"amount out of range 1-{MAX_SCROLL_AMOUNT}: {amount}")
        clean["amount"] = amount
        if "x" in action or "y" in action:
            clean["x"] = _clean_coord(action.get("x"), "x")
            clean["y"] = _clean_coord(action.get("y"), "y")

    elif kind in ("done", "fail"):
        message = _clean_text(action.get("message"), "message",
                              MAX_MESSAGE_LEN, required=False)
        clean["message"] = message or ""

    return clean


def parse_action_json(text: str) -> dict:
    """Extract and validate the action JSON from raw model output.

    Handles plain JSON, ```json fences, and prose around the object.
    Raises ValueError if no valid action object is found.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("model output is empty")

    candidate = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", candidate,
                      re.DOTALL | re.IGNORECASE)
    if fence:
        candidate = fence.group(1).strip()

    # Fast path: the whole thing is one JSON object.
    try:
        return validate_action(json.loads(candidate))
    except (json.JSONDecodeError, ValueError):
        pass

    # Otherwise find the first balanced {...} span and try that.
    start = candidate.find("{")
    while start != -1:
        depth = 0
        in_string = False
        escaped = False
        for i in range(start, len(candidate)):
            ch = candidate[i]
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return validate_action(
                            json.loads(candidate[start:i + 1]))
                    except (json.JSONDecodeError, ValueError):
                        break
        start = candidate.find("{", start + 1)

    raise ValueError(f"no valid action JSON in model output: {text[:200]!r}")


def scale_coords(x: int, y: int, screen_w: int, screen_h: int) -> tuple[int, int]:
    """Convert 0-1000 model coordinates to screen pixels.

    0 maps to the first pixel, 1000 to the last, so every model
    coordinate lands on screen.
    """
    x = _clean_coord(x, "x")
    y = _clean_coord(y, "y")
    for name, size in (("screen_w", screen_w), ("screen_h", screen_h)):
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise ValueError(f"{name} must be a positive integer, got {size!r}")
    px = round(x / 1000 * (screen_w - 1))
    py = round(y / 1000 * (screen_h - 1))
    return px, py


# --- Approval policy (v2) -------------------------------------------------
# Normal actions run without asking. Approval is needed only when the
# action/task touches money, credentials, or something destructive.
# (Blocklisted apps are still refused outright by is_blocked().)

APPROVAL_WORDS = [
    # money / credentials
    "bank", "payment", "pay now", "checkout", "transfer money",
    "send money", "upi", "password", "otp", "card number", "cvv",
    "pin code",
    # destructive
    "delete", "remove permanently", "format", "shutdown", "shut down",
    "restart", "uninstall", "erase", "wipe", "empty recycle",
    "factory reset", "sign out", "log out",
]

_DESTRUCTIVE_KEYS = {"delete"}


def needs_approval(action: dict, task: str = "") -> bool:
    """True if this action must be approved before it runs.

    Checks the task text, the model's reason, typed text, and keys.
    """
    if not isinstance(action, dict):
        return True
    if action.get("action") in ("done", "fail"):
        return False
    haystack = " ".join([
        task or "",
        str(action.get("reason", "")),
        str(action.get("text", "")),
        str(action.get("target", "")),
    ]).lower()
    if is_blocked(haystack):
        return True
    if any(word in haystack for word in APPROVAL_WORDS):
        return True
    keys = [str(k).lower() for k in action.get("keys", [])]
    if any(k in _DESTRUCTIVE_KEYS for k in keys):
        return True
    if "alt" in keys and "f4" in keys:  # close window
        return True
    return False
