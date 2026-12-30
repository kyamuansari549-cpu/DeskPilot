"""Bounded Muse workflow for reviewed typed and spoken Notepad commands."""
import json
import re
import subprocess

import muse_provider
from safety import needs_approval

COMMAND = re.compile(
    r"(?:(?:open|launch)\s+(?:a new )?notepad\s+(?:and\s+)?(?:type|write)|"
    r"(?:notepad|नोटपैड|नोट पैड)\s+(?:(?:kholo|खोलो|खोलकर|में|mein)\s+)?"
    r"(?:(?:aur|और)\s+)?(?:likho|लिखो|type|टाइप करो))"
    r"(?:\s*:\s*|\s+)(.+)", re.I)


def extract_text(task):
    match = COMMAND.fullmatch(task.strip())
    return match.group(1).strip() if match else None


def launch_decision():
    # Same stable DeskPilot chat as every other request. No shell or user text.
    prompt = ('Task: start a new blank Notepad document for typing. '
              'Available actions: open_notepad or fail. Return only JSON '
              '{"action":"open_notepad"} if appropriate, otherwise {"action":"fail"}. '
              'Do not perform any action yourself.')
    result = subprocess.run(muse_provider.wsl_prefix() + [
        "musegadget", "send-user-msg", "--wait", "60",
        "--session-id", muse_provider.session_id(), prompt
    ], capture_output=True, timeout=80, check=True)
    if json.loads(result.stdout) != {"action": "open_notepad"}:
        raise RuntimeError("Muse declined Notepad launch")


def click_point(action, rect):
    if (action.get("action") != "click" or action.get("double") or
            action.get("button", "left") != "left" or action.get("target") or
            needs_approval(action) or "x" not in action or "y" not in action):
        raise RuntimeError("Expected a single editor click")
    x, y = action["x"], action["y"]
    if not (50 <= x <= 950 and 50 <= y <= 950):
        raise RuntimeError("Click too close to editor edge")
    return rect.left + round(rect.width()*x/1000), rect.top + round(rect.height()*y/1000)


def run_note(text, emit, stop, pause):
    import uiautomation as auto
    import check_notepad
    if not text or len(text) > 500 or not text.isprintable() or needs_approval({"action": "type", "text": text}):
        raise RuntimeError("Use a short, non-sensitive single line")
    generation = pause.generation if pause else 0

    def checkpoint():
        if (stop and stop.is_set()) or (pause and (pause.active or generation != pause.generation)):
            raise RuntimeError("Notepad interrupted. Inspect text before restarting.")

    def status(message):
        checkpoint()
        emit({"type": "status", "message": message})

    status("Muse: deciding whether to open Notepad")
    launch_decision()
    checkpoint()
    status("Opening a new Notepad document")
    with auto.UIAutomationInitializerInThread():
        check_notepad.run(text, checkpoint, status)
    emit({"type": "done"})
