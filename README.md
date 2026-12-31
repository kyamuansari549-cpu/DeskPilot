# DeskPilot

### Windows quick check
Double-click **SetupMuse.bat** first. It installs dependencies in .venv and creates .env only when missing. WSL and SDK setup remain separate. Steps 1 and 2 below are the manual alternative.

1. Install Python 3.11 and run `python -m pip install -r requirements.txt` from this folder.
2. If missing, copy .env.example to .env. Set `PROVIDER=muse`. Keep existing credentials private.
3. Before first pairing run `.venv\Scripts\python.exe check_muse.py --ble`.
   This reads the default Linux controller's BlueZ power and peripheral role.
   Missing tools or unreported roles leave BLE unverified. A pass cannot prove pairing.
   Review Linux command and file access before authorizing the SDK on your phone.
   Once paired, double-click **CheckMuse.bat**. For CLI failures verify the selected WSL distro, Python 3.9+
   and the SDK installation below. For pairing issues run `sudo musegadget doctor` inside Linux.
4. After offline checks pass, record your exact bonus balance and regular allowance.
   Pause other Muse tasks. Choose Y to send one generated color image. No desktop is captured.
   Compare the same counters after they refresh. A successful reply checks the image path
   and JSON response only. Rounding, delayed reporting and regular allowance can hide bonus use.
   A failed test can still consume quota. Share only PASS/FAIL lines for troubleshooting.

## Changes since the v4 archive

The original commit is tagged `v4-original`. The first three commits after it cover safety,
Muse provider selection, and voice and privacy settings.

* Stop discards a pending model response. An in-flight network request or an action
  already executing can still finish. Keep the desktop supervised. Window title checks
  cannot detect all sensitive content or other visible windows.
* Detailed logs are off by default. Set `DESKPILOT_LOGS=1` only when debugging.
  Logs may contain prompts and typed text. Screens and visible controls go to the selected provider.
* Set `VOICE_LANGUAGE=hi-IN` for Hindi recognition (best for Hinglish) or
  `en-IN` for Indian English. Recognition is offline with TinyASR on this
  computer; the first use of a language downloads its ~30 MB model pack,
  after that the microphone needs no internet and recordings never leave
  the machine. Review the transcript before starting.
  Set `VOICE_STATUS=1` for Windows offline spoken completion or stop notifications.

### Experimental personal Muse provider

For personal use under [Meta's SDK terms](https://gadgets.muse.ai/sdk-terms).
To use a separate distro without changing the Windows default, set
`MUSE_WSL_DISTRO=DeskPilot-Ubuntu` in the local `.env` using the exact
name from `wsl --list --verbose`. An empty setting uses the default.
Diagnostics and requests use the same setting. The bridge starts in
`/` and passes images over stdin so Windows drive mounts are optional.

Run the service under a dedicated non-admin account. The paired SDK can
execute commands and modify files with that account's permissions.
Consider disabling automatic drive mounts and Windows interop in this
distro before pairing. Use the official installer's hidden token prompt.
With [USB/IP](https://learn.microsoft.com/windows/wsl/connect-usb),
Windows loses access to the attached adapter until it is detached.
Keep a wired input device available.

In your selected WSL Linux distribution install Python 3 and follow the
[Linux SDK pairing instructions](https://github.com/meta/muse-gadget-sdk/tree/main/linux).
Initial pairing needs Bluetooth LE visible to Linux. Windows Bluetooth availability alone does not establish WSL support. The SDK can give Muse command and file access on the Linux host. Review its permissions before pairing.
The CLI must be on the noninteractive WSL PATH. Set `PROVIDER=muse` in the Windows
project's .env and restart DeskPilot. Try a harmless task on an empty desktop first.
Each step uses a fresh side chat and sends the task, step history, visible controls and
a screenshot. Invalid responses stop the run. No Gemini or Cloudflare fallback in this mode.
The separate Bluetooth receiver below is optional and is not required for this provider.
Live WSL compatibility, response format and bonus quota consumption require verification
with a paired account. Check usage before and after. Never commit pairing records.

Run offline tests with `python -m unittest discover -s tests` (requires Tkinter).


A small computer-use agent: you give it a task in plain language, it
looks at your screen, and a vision model decides one action at a time
(click, type, key press, scroll) until the task is done. Think of it
as a minimal, open, do-it-yourself take on tools like OpenAI's Skydive
or DeepSeek Harness — built to learn how they work, not to replace
them.

## How it works

```
task -> screenshot -> vision model (Gemini / Cloudflare) -> one JSON action
     -> safety check -> mouse/keyboard (approval only if dangerous)
     -> new screenshot -> next action ... (max 20 steps)
```

- `agent.py` — the loop: screenshot (`mss`), model call (Gemini or
  Cloudflare Workers AI REST API via `httpx`, with retry + fallback),
  execution (`pyautogui`), logging. Importable for a UI:
  `run(task, on_step=cb, approve=cb, stop_event=event)`.
- `safety.py` — everything the model proposes is checked here before
  it can touch the mouse or keyboard (see Safety below).
- `tests/test_deskpilot.py` — tests for the safety layer.

The model works in a 0-1000 coordinate space on both axes, so it never
needs to know your screen resolution; coordinates are scaled to real
pixels at execution time.

## Setup

Requires Python 3.10+ on Windows (developed for Windows 11; the
safety layer and tests run anywhere).

```powershell
cd deskpilot
pip install -r requirements.txt
copy .env.example .env
```

Then edit `.env`. Three vision providers are supported; `PROVIDER`
picks which one runs:

```
PROVIDER=auto
GEMINI_API_KEY=your-key-here
GEMINI_MODEL=gemini-3.5-flash-lite
CLOUDFLARE_ACCOUNT_ID=your-account-id-here
CLOUDFLARE_API_TOKEN=your-token-here
CLOUDFLARE_MODEL=@cf/meta/llama-3.2-11b-vision-instruct
```

- `PROVIDER=muse` selects the experimental Linux CLI only.
- `PROVIDER=gemini` or `cloudflare` — only that provider.
- `PROVIDER=auto` — Gemini first; if it is overloaded (429/503,
  after 2 retries) the same step falls back to Cloudflare. If only
  Cloudflare keys are filled, Cloudflare goes first.

Free Gemini key: Google AI Studio (https://aistudio.google.com/apikey).
Cloudflare token: dashboard → API Tokens, needs the "Workers AI"
permission. First use of the Llama vision model requires accepting
Meta's license once (a 403 "model agreement" error until accepted).
Keys stay in your local `.env` — never share, commit, or paste them
into a chat.

## Run

```powershell
python agent.py "Open Notepad and type hello world"
```

Normal steps run on their own — no approval prompts. DeskPilot only
stops and asks when a step looks dangerous (delete, shutdown,
uninstall), touches money (payment, checkout, UPI) or credentials
(password, OTP):

```
⚠ Approval needed: click at (812, 940) - click the Delete button
Approve? [y]es / [n]o:
```

Anything other than `y` stops the task.

Detailed run logs require `DESKPILOT_LOGS=1`.

### Supervised desktop controls

Pause suspends new steps. An in-flight request or action can finish.
Resume takes a fresh screen for the next decision and discards pending
proposals from before the pause. Stop ends the run even while paused.
After a provider failure, inspect what already happened and start a new
task describing only the remaining work. No automatic action replay.

Use Mic for each voice turn. Review the transcript before Start. Recording
and agent execution are mutually exclusive. There is no background listening,
continuous screen feed or cross-task memory. Windows uses Unicode keyboard
events for Hindi and mixed text. Test in an empty editor first since some
apps ignore these events.

Start with harmless tasks in safe apps (Notepad, Calculator) until you
trust how it behaves on your machine.

## Safety rules

These are enforced in code, not just promised:

1. **Approval for dangerous actions.** Normal clicks/typing run
   freely; delete/shutdown/payment/password-type actions ask first
   (`needs_approval` in `safety.py`).
2. **Blocklist.** Tasks and actions touching banking, payments,
   password managers, WhatsApp/Telegram/Signal, Windows Settings, Task
   Manager, terminals, and credential prompts are refused
   (`BLOCKED_APPS` in `safety.py`).
3. **Validated actions only.** The model may propose exactly six
   action types — `click`, `type`, `key`, `scroll`, `done`, `fail` —
   with coordinates clamped to 0-1000, text length limits, and an
   allowlist of keys. Anything malformed is rejected, never executed,
   and unknown fields are dropped.
4. **Step limit.** A task stops after 20 actions, finished or not.
5. **Emergency stop.** Slam the mouse into a screen corner
   (pyautogui failsafe) or press Ctrl+C in the terminal.
6. **Optional log.** When enabled, step details are written to `logs/` so a wrong click
   can be traced to the exact decision that caused it.

Note the blocklist matches window titles and task text — it is a
seatbelt, not a vault. Keep banking and password apps closed while
DeskPilot runs, and watch the first runs until you trust it.

## Honest limits

- **Accuracy.** A general vision model is not a trained computer-use
  model. It will sometimes click the wrong thing, misread small text,
  or loop. Dangerous-action approval and the emergency stop exist
  because of this.
- **Speed.** Each step is a screenshot plus an API round trip, so
  expect a few seconds per action. Long tasks take minutes.
- **Cost/quota.** Every step sends a full screenshot to the model.
  Gemini's free tier and Cloudflare's daily free Neurons are fine for
  experiments, not all-day automation. `PROVIDER=auto` spreads the
  load across both.
- **One screen, foreground only.** It controls the mouse and keyboard
  you are using. You cannot use the PC for something else mid-task,
  and it cannot work while the screen is locked.
- **No memory between tasks.** Each run starts from the task text and
  the current screen only.

## Tests

```powershell
python -m pytest tests/
# or, without pytest:
python -m unittest discover tests
```

The tests cover action validation (ranges, types, length limits,
key allowlist), JSON extraction from messy model output, coordinate
scaling, and the blocklist. They need no API key and never touch the
mouse.

## Muse gadget link (v3, experimental)

`muselink.py` registers this laptop with your own Muse as a gadget —
the same protocol MuseDive uses for a phone (learned from
[MuseDive for Android](https://github.com/notef-neighbor/musedive-android),
Apache-2.0, which ports Meta's Apache-2.0 Muse Gadget SDK) — so Muse
itself can call `desk.screen`, `desk.click`, `desk.type`, `desk.key`
and `desk.scroll` here, behind the same local safety gates (payment /
banking / password windows refused; destructive actions need your
approval on the laptop).

How the link works: pairing record → `GET api.muse.ai/fetch_vms` →
`wss://hatch.metaaivm.com/v1/noise` → Noise_XX_25519_AESGCM_SHA256
handshake → `link.register` with `commands_v2` → `link.invoke` /
`link.result` over a protobuf-framed control stream.

**Honest status: untested live.** The protocol code is unit-tested
offline (handshake against a local responder, full session against a
fake server), but it has never talked to Meta's servers. The missing
piece is pairing: an SDK token (`mgst_…` from
gadgets.muse.ai/settings/sdk-tokens) only authorises a Bluetooth
pairing ceremony with the Muse app, which mints the device
access/refresh tokens. DeskPilot cannot run that ceremony on Windows
yet, so today it imports a `muse-pairing.json` made by an existing
tool (`MUSE_PAIRING_FILE` in `.env`), or the same values pasted into
`.env`. Never paste tokens into chat or commit `.env`.

Run it (after pairing values are in `.env`):

```powershell
python muselink.py
```

Roadmap for this part: (1) verify the live link with a real pairing
record and fix whatever Meta's servers object to; (2) Windows BLE
peripheral pairing (WinRT) so no external tool is needed; (3) screen
JPEG upload to the VM (`/fs/upload`) like MuseDive, instead of inline
base64; (4) voice turns over the same session.

### Pairing on Windows (v4, experimental)

`blepair.py` makes the laptop itself the Bluetooth gadget, so no
external pairing tool is needed. It advertises the Muse Gadget SDK
setup service as `MG-deskpilot`; the protocol state machine lives in
`pairing.py`. Steps:

1. `pip install -r requirements.txt` (installs the `winrt` Bluetooth
   packages on Windows).
2. Get an SDK token from gadgets.muse.ai/settings/sdk-tokens and put
   it in `.env` as `MUSE_SDK_TOKEN=mgst_…` (file only, never chat).
3. Turn laptop Bluetooth on, keep the phone nearby.
4. Run `python blepair.py`.
5. On the phone, Muse app → Settings → Devices → turn on
   **Developer mode**, then **Add Device (+)** and pick
   `MG-deskpilot`. Finish within 10 minutes.
6. On success it saves `muse-pairing.json` and exits; then run
   `python muselink.py`.

Honest status: written against the WinRT API documentation and
MuseDive's open code, unit-tested offline for the non-Bluetooth
parts, but **not yet tried on a real Windows laptop** — the first
real Bluetooth test happens there.

## Milestones

- **M1 — Loop proof:** screenshot -> model -> one approved click.
  Done in the first prototype.
- **M2 — Full loop:** approval per action, blocklist, step limit,
  emergency stop, run logs. This is where the project is now.
- **M3 — Polish:** a small UI with task history, better grounding
  (zoomed crops before clicking), and a public GitHub release with a
  demo recording.

### Live Notepad check (Windows)

Run `.venv\Scripts\python.exe check_notepad.py --live` with a paired Muse.
This uses quota. Leave Notepad focused and do not touch the keyboard or
mouse during the check. The harness launches an empty temporary text file,
sends only the blank editor image to Muse, accepts only the expected mixed
English/Hindi typing proposal and verifies the result using UI Automation.
It leaves the test tab open and unsaved. Close it without saving after review.
The check requires a Pillow build with ImageGrab window support and a
compatible Windows Notepad editor. During Unicode typing, Stop or Pause
can leave partial text and ends the task to avoid duplicate input.

### Phase 11 supervised Muse navigation

On Windows with PROVIDER=muse, type or dictate one of these commands.

- Open Notepad and type Hello DeskPilot
- Notepad kholo aur likho Namaste
- नोटपैड खोलो और लिखो नमस्ते दुनिया

Use Mic to begin and press it again to transcribe offline (TinyASR). Check the
transcript and the scope label before Start. **Notepad only** runs the
restricted flow. Other tasks use the general desktop agent and can send
desktop screenshots and visible controls. Voice language defaults to en-IN;
set VOICE_LANGUAGE=hi-IN in .env and restart for Hindi recognition. The
first mic use downloads the language pack (~30 MB); after that it is offline.

The restricted flow makes up to three Muse requests (launch decision,
click and typing). It opens a temporary file via Windows Notepad, checks
the proposed click against the editor, shares blank editor images and
the requested text, then checks exact text locally. Keep the editor
focused and unobstructed. Use one non-sensitive line of up to 500 printable
characters. Stop or Pause cancels this flow. Check partial input before
starting again. The temporary file remains and the open text is unsaved.
Other apps do not have this dedicated launch and readback flow.

### Floating command bar

Double-click DeskPilot.bat. Click **Control computer** to type, or use
the microphone icon to dictate. Check the scope shown below your draft
before pressing Enter or the up arrow. The pause and stop controls appear
during a task. Escape stops a running task or collapses the idle panel.
Drag the border to reposition it. Right-click for the avatar or Quit.
