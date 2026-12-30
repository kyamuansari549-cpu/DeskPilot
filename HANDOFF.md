# DeskPilot continuity notes

Goal: personal Windows desktop assistant with supervised screen, mouse and voice control. Prefer the owner's existing Meta Muse quota. The reported 5B bonus balance and eligibility for SDK use remain unverified. Never silently switch providers in Muse mode.

## Verified through 8fd3572

Original archive tagged v4-original. Phases 1–5 addressed Stop and approval handling, false success, clicks, sensitive screen checks, experimental Muse provider, voice settings, private logging defaults, image size and diagnostics. The Windows CI runner passed local setup, provider selection and offline tests. Live desktop and account behavior remain unverified.

The owner's phase 5 ZIP check passed Python and Pillow but failed desktop imports, Muse selection, Linux Python and Gadget CLI. No live request was sent. The later SetupMuse.bat is in main. Preserve local edits and .env when moving from a ZIP to Git. Never print or commit credentials or pairing records.

## Next phases

6. On Windows inspect the local checkout and README. Run SetupMuse.bat --local and .venv\\Scripts\\python.exe check_muse.py. Confirm PROVIDER=muse, Windows imports, wsl --list --verbose, default Linux Python and musegadget CLI. Diagnose each failure separately. Run .venv\\Scripts\\python.exe -m unittest discover -s tests.
7. Verify BLE visibility in Linux before attempting initial official SDK pairing. WSL may lack Bluetooth access. Review SDK command and file access with the owner. The owner handles phone authentication. The separate experimental blepair.py and muselink.py receiver is not the CLI provider. Use CheckMuse.bat for one synthetic image with the owner's agreement. Compare regular and bonus counters before and after reporting updates. A reply alone cannot verify billing.
8. Test supervised harmless tasks, cancellation, approval and connection loss. Improve status and recovery without replaying actions. Then evaluate opt-in conversational voice, Hindi typing and screen updates with explicit pause controls. Keep memory opt-in.

Keep phase commits separate, run regression tests and record actual results and unresolved issues here. Report progress in Hinglish.

## Phase 6 - Diagnose missing WSL disks during offline setup

SetupMuse.bat --local succeeded on Windows Python 3.12.10. Pillow, desktop imports and Muse selection passed. Ubuntu is the default WSL2 distro but MountDisk/ERROR_PATH_NOT_FOUND prevents startup. Linux Python and CLI checks remain blocked. Recover the registered disk before retrying. Offline suite ran 100 tests with one Linux-only skip and no failures.

## Phase 7 - Check Linux BLE readiness before pairing

Ran --ble on Windows. WSL disk failure blocked controller detection. No pairing or quota request attempted. Owner review of Linux file and command access, phone authentication and explicit consent for the image test remain pending. Compare both counters after refresh. Offline suite ran 101 tests with one skip and no failures.

## Phase 8 - Pause supervised runs and support Windows Unicode input

Windows suite ran 105 tests with one Linux-only skip and no failures. Hidden Tk smoke passed Pause, Resume and synthetic Hindi transcript review. Simulated approval, cancellation, stale replies, disconnect after one click and Unicode event construction passed. Voice stays push-to-talk per turn and screen updates stay task-scoped. Memory remains off. Real microphone, target editor input and live Muse desktop actions remain unverified.

## Phase 9 - Separate WSL target and SDK setup

Configured DeskPilot-Ubuntu (Ubuntu 24.04, WSL2) using MUSE_WSL_DISTRO in
the ignored local .env. The original default Ubuntu registration is unchanged.
Linux Python 3.12.3, the official musegadget CLI and the running SDK service
passed offline checks. The service account is non-admin. Windows drive
automount and interop are disabled in the dedicated distro configuration.
BlueZ and Realtek firmware are installed. The BLE check found no controller.
USB forwarding, token setup, phone pairing, live quota checks and supervised
Muse tasks remain pending. Keep the adapter on Windows outside pairing.

Windows ran 106 tests with one Linux-only skip and no failures. A separate
mock CLI check in WSL verified temporary image removal. Windows SendInput
typed mixed Hindi and English into a temporary focused Tk editor correctly.

### Phase 9 follow-up - real BLE verification

usbipd-win 5.3.0 temporarily attached the Realtek adapter to DeskPilot-Ubuntu.
The WSL kernel could not find rtl8852bu firmware in the distro alone. Staging
the uncompressed firmware and config from Ubuntu linux-firmware-realtek in
a root-only temporary folder under /mnt/wsl (rtl_bt subdirectory), temporarily
setting firmware_class.path to that folder and reloading btusb fixed it.
Reset the firmware path after loading. BlueZ reported powered and peripheral.
check_muse.py --ble passed all checks while attached. Windows Bluetooth was
restored and the USB binding removed. Reattach before initial pairing and
repeat the firmware step if necessary. Local token prompt launch was blocked.
No token entered, phone pairing, live image, quota or desktop run verified.

### Phase 9 - Official pairing and live image verified

The official interactive SDK installer completed phone pairing in the
dedicated distribution. The SDK reported paired and the service was active.
Both local credential files are root-owned with mode 0600. USB forwarding
was detached and unbound, and the Windows Realtek adapter returned to OK.
With Bluetooth returned to Windows, one approved check_muse.py --live
probe passed the generated color and JSON checks (exit 0). No desktop was
captured. This confirms the image round trip, without establishing which
allowance was charged. Do not repeat the probe automatically.
The Windows regression suite ran 106 tests with one Linux-only skip.
Supervised live desktop operation remains unverified. Review visible
content and get consent before sending screenshots or performing actions.

## Phase 10 - Supervised live Notepad typing

The first Muse proposal was correct but Notepad dropped and repeated Hindi
characters. A local replay with 80 ms pacing passed. A second live request
then passed exact UI Automation readback of "Hello DeskPilot! नमस्ते दुनिया!".
The harness opened Notepad locally, sent only the blank editor image and
restricted execution to the expected text with per-character focus checks.
No general desktop navigation, mouse targeting, voice or billing verification.
Windows regression suite ran 108 tests with one Linux-only skip and no failures.
The owner reported weekly usage unchanged at 17% after the earlier image
probes, with additional usage shown as 0% (5B left). Actual charges unknown.

## Phase 11 - Muse Notepad navigation and reviewed voice input

Live Windows run passed the Muse launch decision, local Notepad startup,
editor image, mouse click, mixed Hindi/English input and exact readback.
No desktop-wide screenshot was needed. The dedicated route is limited to
Notepad. The regular desktop route remains separate. Windows ran 113 tests
with one Linux-only skip and no failures. A hidden Tk smoke test used a
synthetic Hindi transcript, reviewed Start and a mocked navigation worker.
An input device was detected. Real speech recognition remains unverified.

## Phase 12 - Floating UI

Matched the supplied Windows idle reference at 300 x 45 pixels, centered
23 pixels from the top. Clicking expands a custom task and review panel.
Windows UI checks covered sizing, transcript review, draft retention,
pause, resume, stop and reset. 114 tests ran with one Linux-only skip.

## Phase 13 checkpoint - in progress

User requested continuous local Hindi/English voice commands, silent written
responses in a white rounded overlay on the right and a visible quit X.
Keep DeskPilot closed until the user asks to launch it. Local multilingual
Whisper base is installed under .venv/voice-base. live_voice.py contains
the local recognizer. UI wiring, interrupt tests and final validation pending.
This checkpoint does not enable recording or automatic execution.
