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


def wsl_hint(output):
    if b'MountDisk/ERROR_PATH_NOT_FOUND' in output.replace(b'\x00', b''):
        return 'WSL disk path missing. Locate or restore ext4.vhdx. Avoid unregistering the distro.'
    return 'Run wsl --list --verbose in PowerShell. Check the default distribution.'


def ble_ready(output):
    lines = {line.strip().lower() for line in output.splitlines()}
    return 'powered: yes' in lines and 'roles: peripheral' in lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--ble', action='store_true', help='Check Linux BLE before first pairing')
    args = parser.parse_args()
    windows = os.name == 'nt'
    import agent
    import muse_provider
    agent.load_env()
    prefix = muse_provider.wsl_prefix() if windows else []
    checks = [
        ('Python 3.10+', sys.version_info >= (3, 10)),
        ('Pillow', ['-c', 'from PIL import Image']),
        *((f"Import {module}", ["-c", f"import {module}"])
          for module in ("tkinter", "mss.tools", "pyautogui", "uiautomation") if windows),
        ('Muse provider selected in .env', ['-c', 'import agent; agent.load_env(); raise SystemExit(agent.provider_order()!=["muse"])']),
        *([("WSL selected distro", prefix + ["/bin/true"])] if windows else []),
        ('Linux Python 3.9+', prefix + ['python3','-c','import sys; raise SystemExit(sys.version_info < (3,9))']),
        ('Gadget SDK CLI', prefix + ['musegadget','send-user-msg','--help']),
    ]
    if args.ble:
        checks.insert(-2, ('Linux BLE', prefix + ['bluetoothctl', 'show']))
    ready = linux_ready = True
    for name, command in checks:
        if name in ("Linux BLE", "Linux Python 3.9+", "Gadget SDK CLI") and not linux_ready:
            print("SKIP", name, "- fix the previous Linux check first")
            continue
        if isinstance(command, bool):
            passed = command
        else:
            if command[0] == '-c':
                command = [sys.executable] + command
            diagnostic = b''
            try:
                result = subprocess.run(command, capture_output=True, timeout=20)
                passed = result.returncode == 0
                if name == 'Linux BLE':
                    passed &= ble_ready(result.stdout.decode('utf-8', errors='replace'))
                diagnostic = result.stdout + result.stderr
            except (OSError, subprocess.TimeoutExpired):
                passed = False
        print('PASS' if passed else 'FAIL', name, flush=True)
        if not passed:
            if name == "WSL selected distro":
                print(wsl_hint(diagnostic))
                linux_ready = False
            elif name == 'Linux BLE':
                print('Check BlueZ and bluetoothctl show in Linux for power and peripheral role.')
            elif name == "Linux Python 3.9+":
                print("Check python3 --version inside Linux.")
                linux_ready = False
            elif name == "Gadget SDK CLI":
                print("Check musegadget send-user-msg --help inside Linux. See SDK setup in README.")
            elif name.startswith("Muse provider"):
                print("Set PROVIDER=muse in .env and check any system PROVIDER override.")
            elif name == "Import tkinter":
                print("Enable Tcl/Tk in the Windows Python installer.")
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
    print('PASS Muse image and JSON response.' if passed else
          'FAIL Muse image or JSON response. Check pairing and service status.')
    print('Compare regular and bonus balances after usage updates. This test cannot read them.')
    return 0 if passed else 2


if __name__ == '__main__':
    sys.exit(main())
