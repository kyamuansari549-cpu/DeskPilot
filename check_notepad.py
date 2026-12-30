"""Opt-in live Muse test with an isolated Notepad editor."""
import io
import os
from pathlib import Path
import subprocess
import tempfile
import time

import agent

TEXT = "Hello DeskPilot! नमस्ते दुनिया!"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def check_proposal(action, text=TEXT):
    require(action.get("action") == "type" and action.get("text") == text,
            "Muse did not propose the exact test text. No action taken.")
    # Never forward model coordinates or targets to the desktop.
    proposal = {"action": "type", "text": text}
    require(not agent.needs_approval(action, text) and
            not agent.is_blocked(action.get("reason", "") + " " + text),
            "Safety check failed")
    return proposal


def run(text=TEXT, checkpoint=lambda: None, status=None):
    import uiautomation as auto
    from PIL import ImageGrab

    agent.load_env()
    require(agent.provider_order() == ["muse"], "Select Muse first")
    with tempfile.NamedTemporaryFile(prefix="DeskPilot-", suffix=".txt", delete=False) as f:
        path = Path(f.name)
    checkpoint()
    subprocess.Popen([str(Path(os.environ["SystemRoot"]) / "System32/notepad.exe"), str(path)])
    for _ in range(60):
        time.sleep(.2)
        checkpoint()
        editor = auto.GetFocusedControl()
        if editor and editor.ClassName in ("RichEditD2DPT", "Edit") and path.stem in editor.GetTopLevelControl().Name:
            break
    else:
        raise RuntimeError("Fresh Notepad editor did not receive focus")
    window = editor.GetTopLevelControl()
    handle = editor.NativeWindowHandle
    require(window.ClassName == "Notepad" and handle, "Unsupported editor")

    def guard():
        checkpoint()
        agent.pyautogui.failSafeCheck()
        current = auto.GetFocusedControl()
        require(current and current.NativeWindowHandle == handle and
                current.GetTopLevelControl().NativeWindowHandle == window.NativeWindowHandle and
                path.stem in window.Name, "Editor focus or tab changed")

    def contents():
        guard()
        return editor.GetTextPattern().DocumentRange.GetText(-1)

    time.sleep(.5)
    require(contents() == "", "Editor is not blank")
    frame = ImageGrab.grab(window=handle)
    require(frame.size == (editor.BoundingRectangle.width(), editor.BoundingRectangle.height())
            and frame.getcolors(4) is not None and contents() == "",
            "Unexpected editor image")
    data = io.BytesIO()
    frame.save(data, "PNG")
    if status:
        from navigation import click_point
        status("Muse: selecting a point inside the blank editor")
        action = agent.ask_model("Click once at the center of this empty Notepad editor "
                                 "to prepare for typing. Return click with x and y, no target.",
                                 ["Opened Notepad"], data.getvalue())
        require(contents() == "", "Editor changed before click")
        x, y = click_point(action, editor.BoundingRectangle)
        hit = auto.ControlFromPoint(x, y)
        require(hit and hit.NativeWindowHandle == handle, "Click obstructed")
        guard()
        agent.pyautogui.click(x, y)
        time.sleep(.3)
        require(contents() == "", "Editor changed after click")
        status("Muse: checking the typing action")
        frame = ImageGrab.grab(window=handle)
        require(frame.getcolors(4) is not None and contents() == "", "Unexpected editor image")
        data = io.BytesIO()
        frame.save(data, "PNG")
    task = ("The blank Notepad editor is already clicked and focused. "
            "Return one type action without coordinates or target. Type exactly: " + text)
    action = agent.ask_model(task, [], data.getvalue())
    print("Muse action:", action["action"], flush=True)
    proposal = check_proposal(action, text)
    require(contents() == "", "Editor changed during inference")
    agent.execute(proposal, input_guard=guard)
    time.sleep(.5)
    require(contents() == text, "Notepad text mismatch. Inspect before retrying.")
    print("PASS exact Notepad text. Document left open, unsaved.")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True,
                        help="Send a blank editor image to Muse and type in a new test file")
    parser.parse_args()
    run()
