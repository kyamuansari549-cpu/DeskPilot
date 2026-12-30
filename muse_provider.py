"""Local Linux Gadget SDK bridge. Windows runs the same helper inside WSL."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid


MAX_IMAGE = 2 * 1024 * 1024
SESSION_FILE = Path(__file__).with_name(".deskpilot-session-id")


def session_id():
    """One stable Muse chat for every DeskPilot request.

    A fresh --session-id per request opens a new side chat in Muse each
    time and loses context between steps. Reuse one id instead: from
    DESKPILOT_MUSE_SESSION_ID if set, else a small file beside this module
    (created once, gitignored). Delete that file to start a fresh chat.
    """
    configured = os.getenv("DESKPILOT_MUSE_SESSION_ID", "").strip()
    if configured:
        return configured
    try:
        saved = SESSION_FILE.read_text("utf8").strip()
        uuid.UUID(saved)
        return saved
    except (OSError, ValueError):
        pass
    fresh = str(uuid.uuid4())
    try:
        SESSION_FILE.write_text(fresh + "\n", "utf8")
    except OSError:
        pass
    return fresh


def wsl_prefix():
    distro = os.getenv("MUSE_WSL_DISTRO", "").strip()
    target = ["--distribution", distro] if distro else []
    return ["wsl.exe", *target, "--cd", "/", "--exec"]


def fit_image(png):
    """Preserve aspect ratio so normalized click coordinates stay valid."""
    if len(png) <= MAX_IMAGE:
        return png
    from PIL import Image
    with Image.open(io.BytesIO(png)) as source:
        frame = source.convert("RGB")
    while True:
        frame.thumbnail(tuple(max(1, v * 3 // 4) for v in frame.size))
        output = io.BytesIO()
        frame.save(output, format="PNG")
        if output.tell() <= MAX_IMAGE:
            return output.getvalue()


def request(prompt, png, session=None):
    png = fit_image(png)
    session = session or session_id()
    if os.name == "nt":
        # Keep the screenshot on stdin and create the temporary file in Linux.
        # The session id travels with the prompt so the Linux helper reuses
        # the same Muse chat instead of minting a new one inside WSL.
        command = wsl_prefix() + ["python3", "-c", Path(__file__).read_text("utf8")]
        payload = json.dumps({"prompt": prompt, "session_id": session}).encode()
        result = subprocess.run(command, input=payload + b"\n" + png,
                                capture_output=True, timeout=85)
    else:
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "screen.png"
            image.write_bytes(png)
            result = subprocess.run(
                ["musegadget", "send-user-msg", "--wait", "60",
                 "--session-id", session, "--image", str(image), prompt],
                capture_output=True, timeout=75)
    if result.returncode:
        raise RuntimeError("Muse request failed. Check SDK pairing and musegadget in Linux/WSL.")
    return result.stdout.decode("utf8").strip()


if __name__ == "__main__":
    message = json.loads(sys.stdin.buffer.readline())
    if isinstance(message, dict):
        prompt, session = message["prompt"], message.get("session_id")
    else:  # older Windows side sent the bare prompt string
        prompt, session = message, None
    sys.stdout.buffer.write(request(prompt, sys.stdin.buffer.read(), session).encode("utf8"))
