"""Offline by default. --live sends one synthetic vision challenge."""
import argparse
import io
import os
import secrets
import subprocess
import sys


def probe():
    from PIL import Image
    import muse_provider
    from safety import parse_action_json

    color = secrets.choice(['red', 'blue', 'green', 'yellow'])
    image = io.BytesIO()
    Image.new("RGB", (256, 256), color).save(image, "PNG")
    reply = muse_provider.request(
        'What color fills this picture? Return only JSON {"action":"done",'
        '"reason":"COLOR"} replacing COLOR with one lowercase English color word.',
        image.getvalue())
    result = parse_action_json(reply)
    return result['action'] == 'done' and result.get('reason', '').strip().lower() == color


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    args = parser.parse_args()
    windows = os.name == 'nt'
    prefix = ['wsl.exe', '--exec'] if windows else []
    checks = [
        ('Python 3.10+', sys.version_info >= (3, 10)),
        ('Pillow', ['-c', 'from PIL import Image']),
        ('Desktop imports', ['-c', 'import tkinter,mss.tools,pyautogui,uiautomation'] if windows else True),
        ('Muse provider selected in .env', ['-c', 'import agent; agent.load_env(); assert agent.provider_order()==["muse"]']),
        ('Linux Python 3.9+', prefix + ['python3','-c','import sys; assert sys.version_info >= (3,9)']),
        ('Gadget SDK CLI', prefix + ['musegadget','send-user-msg','--help']),
    ]
    ready = True
    for name, command in checks:
        if name == 'Desktop imports' and not windows:
            print('SKIP Windows desktop imports')
            continue
        if isinstance(command, bool):
            passed = command
        else:
            if command[0] == '-c':
                command = [sys.executable] + command
            try:
                passed = subprocess.run(command, capture_output=True, timeout=20).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                passed = False
        print('PASS' if passed else 'FAIL', name, flush=True)
        ready &= passed
    if not ready:
        print('Resolve failed checks using README.md. No request sent.')
        return 1
    if not args.live:
        print('Offline checks passed. Pairing and quota remain unverified.')
        return 0
    try:
        passed = probe()
    except Exception:
        passed = False
    print('PASS' if passed else 'FAIL', 'Muse image and JSON response. Check pairing if failed.')
    print('Compare your bonus balance in Muse after usage updates. This test cannot read it.')
    return 0 if passed else 2


if __name__ == '__main__':
    sys.exit(main())
