"""Screen-tree reading for DeskPilot v3.

Idea borrowed from MuseDive for Android (Apache-2.0, see NOTICE):
besides the screenshot, read the actual list of on-screen controls
(name, type, position) so the model can pick a control by name and
clicks land in the middle of the real button instead of a guessed
pixel. On Windows this uses UI Automation (the `uiautomation`
package); on Android MuseDive uses the accessibility service.

Rules kept from that design:
- Password fields are never read: their text is replaced with
  "[password field]" before anything reaches the model.
- The control list is capped, so the prompt stays small.
- If UI Automation is unavailable (package missing, not Windows,
  any error), return an empty list - DeskPilot falls back to
  screenshot-only mode instead of crashing.
"""

from __future__ import annotations

import sys

MAX_CONTROLS = 120
MAX_NAME_LEN = 80
PASSWORD_LABEL = "[password field]"

# Control types worth telling the model about. Containers/panes are
# walked through but not listed unless they carry a name.
_INTERESTING = {
    "ButtonControl", "EditControl", "CheckBoxControl", "RadioButtonControl",
    "ComboBoxControl", "ListItemControl", "MenuItemControl", "TabItemControl",
    "HyperlinkControl", "TextControl", "ImageControl", "SliderControl",
    "TreeItemControl", "DataItemControl", "SplitButtonControl",
}


def foreground_title() -> str:
    """Title of the foreground window on Windows, '' anywhere else."""
    if sys.platform != "win32":
        return ""
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value or ""
    except Exception:
        return ""


def _control_dict(ctrl, screen_w: int, screen_h: int) -> dict | None:
    try:
        rect = ctrl.BoundingRectangle
        left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        return None
    if right <= left or bottom <= top:
        return None
    is_password = False
    try:
        is_password = bool(ctrl.IsPassword)
    except Exception:
        pass
    name = ""
    try:
        name = (ctrl.Name or "").strip()
    except Exception:
        pass
    if is_password:
        name = PASSWORD_LABEL
    elif len(name) > MAX_NAME_LEN:
        name = name[:MAX_NAME_LEN] + "…"
    ctype = type(ctrl).__name__.replace("Control", "") or "Control"
    cx = (left + right) // 2
    cy = (top + bottom) // 2
    return {
        "name": name,
        "type": ctype,
        "bounds": (left, top, right, bottom),
        "center_px": (cx, cy),
        # 0-1000 space, same as the model's coordinates
        "x": max(0, min(1000, round(cx / screen_w * 1000))) if screen_w else 0,
        "y": max(0, min(1000, round(cy / screen_h * 1000))) if screen_h else 0,
        "is_password": is_password,
    }


def read_controls(max_controls: int = MAX_CONTROLS) -> list[dict]:
    """Controls of the foreground window, [] if unavailable."""
    if sys.platform != "win32":
        return []
    try:
        import uiautomation as auto
    except Exception:
        return []
    try:
        root = auto.GetForegroundControl()
        if root is None:
            return []
        try:
            import pyautogui

            screen_w, screen_h = pyautogui.size()
        except Exception:
            screen_w, screen_h = 1920, 1080
        found: list[dict] = []

        def walk(ctrl, depth: int) -> None:
            if len(found) >= max_controls or depth > 12:
                return
            if type(ctrl).__name__ in _INTERESTING:
                item = _control_dict(ctrl, screen_w, screen_h)
                if item and (item["name"] or item["is_password"]):
                    found.append(item)
            try:
                children = ctrl.GetChildren()
            except Exception:
                return
            for child in children:
                walk(child, depth + 1)
                if len(found) >= max_controls:
                    return

        walk(root, 0)
        return found
    except Exception:
        return []


def format_for_prompt(controls: list[dict]) -> str:
    """Compact control list for the model prompt ('' if none)."""
    if not controls:
        return ""
    lines = [
        "On-screen controls (name, type, center in 0-1000 coords). "
        "For click/type you may set \"target\" to a control's exact name "
        "instead of guessing x,y:"
    ]
    for c in controls:
        lines.append(f'- [{c["type"]}] "{c["name"]}" at ({c["x"]}, {c["y"]})')
    return "\n".join(lines)


def find_target(controls: list[dict], name: str) -> dict | None:
    """Find a control by name: exact match first, then substring."""
    if not name:
        return None
    wanted = name.strip().lower()
    for c in controls:
        if c["name"].lower() == wanted:
            return c
    for c in controls:
        if wanted in c["name"].lower():
            return c
    return None
