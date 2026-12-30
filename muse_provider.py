"""Local Linux Gadget SDK bridge. Windows runs the same helper inside WSL."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid


def request(prompt, png):
    if os.name == "nt":
        # Keep the screenshot on stdin and create the temporary file in Linux.
        command = ["wsl.exe", "--exec", "python3", "-c", Path(__file__).read_text("utf8")]
        result = subprocess.run(command, input=json.dumps(prompt).encode() + b"\n" + png,
                                capture_output=True, timeout=85)
    else:
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "screen.png"
            image.write_bytes(png)
            result = subprocess.run(
                ["musegadget", "send-user-msg", "--wait", "60",
                 "--session-id", str(uuid.uuid4()), "--image", str(image), prompt],
                capture_output=True, timeout=75)
    if result.returncode:
        raise RuntimeError("Muse request failed. Check SDK pairing and musegadget in Linux/WSL.")
    return result.stdout.decode("utf8").strip()


if __name__ == "__main__":
    message = json.loads(sys.stdin.buffer.readline())
    sys.stdout.buffer.write(request(message, sys.stdin.buffer.read()).encode("utf8"))
