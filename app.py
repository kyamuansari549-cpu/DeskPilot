"""DeskPilot floating bar UI (Skydive-style).

Run:  python app.py     (or double-click DeskPilot.bat)

A small always-on-top dark bar at the top of the screen:
  [drag grip] [task box................] [Mic] [Start/Stop] [x]
  status line: current step / state

- Type a task, or press Mic and speak (Hindi/Hinglish/English, en-IN).
  Press Mic again to stop recording; the recognised text lands in the
  task box so you can check/edit it before starting.
- Start runs the agent in a background thread. Normal actions run
  without asking; only dangerous actions (decided by agent core)
  pop up a Yes/No approval.
- Stop asks the agent to halt at the next step boundary.

Voice needs: SpeechRecognition + sounddevice + numpy (requirements.txt)
and an internet connection (Google Web Speech API, free). If the mic or
libraries are missing, the bar shows a clear error instead of crashing;
you can still type, or use Windows dictation (Win+H) into the task box.

Avatar mode (v3, MuseDive-style): press "Avatar" on the bar to shrink
DeskPilot into a small floating pixel face in the screen corner.
Click the face to bring the bar back, drag it anywhere, right-click
for a menu (open bar / voice / quit). The face animates with state:
idle (blinks, smiles), listening (pulsing ring, mouth moves),
thinking/working (spinning ring, moving dots), alert (red ring while
an approval is waiting), done (happy eyes), error (crossed eyes).
"""

from __future__ import annotations

import math
import os
import subprocess
import queue
import threading
import tkinter as tk

# ---------------------------------------------------------------- theme
BG = "#1b1e24"
BG_ENTRY = "#262b33"
FG = "#e8eaed"
FG_DIM = "#9aa3ad"
ACCENT = "#5bb5a5"
DANGER = "#e0655a"
FONT = ("Segoe UI", 10)
FONT_SMALL = ("Segoe UI", 8)

MAX_RECORD_SECONDS = 20
SAMPLE_RATE = 16000

# Avatar mode: a small floating pixel face. The window background uses a
# colour key made transparent on Windows, so only the round face shows.
AVATAR_SIZE = 84
AVATAR_KEY = "#010203"          # transparent colour key (Windows)
FACE_BG = "#22303a"
FACE_EDGE = "#2c3a44"


def describe_action(action) -> str:
    """Human-readable one-liner for an action dict (or pass strings through)."""
    if isinstance(action, str):
        return action
    if not isinstance(action, dict):
        return str(action)
    kind = action.get("action", "?")
    reason = action.get("reason", "")
    if kind == "click":
        base = f"click at ({action.get('x')}, {action.get('y')})"
    elif kind == "type":
        base = f"type {action.get('text', '')!r}"
    elif kind == "key":
        base = "press " + "+".join(action.get("keys", []))
    elif kind == "scroll":
        base = f"scroll {action.get('direction', 'down')}"
    else:
        base = kind
    return f"{base} - {reason}" if reason else base


def speak_status(ok):
    """Use Windows offline speech. Only fixed status strings reach PowerShell."""
    message = "Task completed" if ok else "Task stopped"
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                        "Add-Type -AssemblyName System.Speech; "
                        "$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                        f"$voice.Speak('{message}')"], timeout=12, check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        print("Status speech unavailable")


class Pause:
    active = False
    generation = 0

    def toggle(self):
        self.active = not self.active
        self.generation += 1


class DeskPilotBar:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.ui_queue: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.recording = False
        self._record_stop = threading.Event()
        self._approval_result: queue.Queue = queue.Queue()
        # Avatar mode state: idle | listening | thinking | alert | done | error
        self.avatar_state = "idle"
        self._anim_frame = 0
        self._avatar_win: tk.Toplevel | None = None
        self._avatar_canvas: tk.Canvas | None = None
        self._avatar_visible = False
        self._avatar_drag: dict = {}
        self._tooltip: tk.Toplevel | None = None

        root.overrideredirect(True)          # no title bar: floating pill
        root.attributes("-topmost", True)    # always on top
        root.configure(bg=BG)
        width, height = 800, 74
        x = max(0, (root.winfo_screenwidth() - width) // 2)
        root.geometry(f"{width}x{height}+{x}+12")

        top = tk.Frame(root, bg=BG)
        top.pack(fill="x", padx=8, pady=(8, 2))

        grip = tk.Label(top, text="::", bg=BG, fg=FG_DIM, font=FONT,
                        cursor="fleur")
        grip.pack(side="left", padx=(0, 6))
        grip.bind("<ButtonPress-1>", self._drag_start)
        grip.bind("<B1-Motion>", self._drag_move)
        tk.Label(top, text="DeskPilot", bg=BG, fg=ACCENT,
                 font=("Segoe UI", 10, "bold")).pack(side="left", padx=(0, 8))

        self.entry = tk.Entry(top, bg=BG_ENTRY, fg=FG, insertbackground=FG,
                              relief="flat", font=FONT)
        self.entry.pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 6))
        self.entry.bind("<Return>", lambda _e: self.toggle_run())
        self.entry.bind("<KeyRelease>", self.preview_scope)
        self.entry.focus_set()

        self.mic_btn = self._button(top, "Mic", self.toggle_record)
        self.pause_btn = self._button(top, "Pause", self.toggle_pause)
        self.pause_btn.configure(state="disabled")
        self.run_btn = self._button(top, "Start", self.toggle_run, accent=True)
        self._button(top, "Avatar", self.show_avatar)
        self._button(top, "x", root.destroy)

        self.status = tk.Label(root, text="Ready. Task likho ya Mic dabakar bolo.",
                               bg=BG, fg=FG_DIM, font=FONT_SMALL, anchor="w")
        self.status.pack(fill="x", padx=12, pady=(0, 6))

        self._build_avatar()
        root.after(100, self._poll_queue)
        root.after(120, self._animate_avatar)

    # ------------------------------------------------------------ widgets
    def _button(self, parent, text, command, accent=False):
        btn = tk.Button(parent, text=text, command=command, relief="flat",
                        bg=ACCENT if accent else BG_ENTRY,
                        fg="#10201c" if accent else FG,
                        activebackground=ACCENT, activeforeground="#10201c",
                        font=FONT, padx=10, pady=3, cursor="hand2")
        btn.pack(side="left", padx=(0, 6))
        return btn

    def _drag_start(self, event):
        self._drag_xy = (event.x_root - self.root.winfo_x(),
                         event.y_root - self.root.winfo_y())

    def _drag_move(self, event):
        dx, dy = self._drag_xy
        self.root.geometry(f"+{event.x_root - dx}+{event.y_root - dy}")

    def set_status(self, text: str, color: str = FG_DIM) -> None:
        self.status.configure(text=text[:140], fg=color)

    # ------------------------------------------------------------ avatar
    def _build_avatar(self) -> None:
        """Create the floating avatar window, hidden until show_avatar()."""
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=AVATAR_KEY)
        try:
            # Windows colour-key transparency: only the round face shows.
            win.attributes("-transparentcolor", AVATAR_KEY)
        except tk.TclError:
            pass  # other platforms: face sits on a dark square, still fine
        size = AVATAR_SIZE
        x = max(0, win.winfo_screenwidth() - size - 28)
        y = max(0, win.winfo_screenheight() - size - 110)
        win.geometry(f"{size}x{size}+{x}+{y}")
        canvas = tk.Canvas(win, width=size, height=size, bg=AVATAR_KEY,
                           highlightthickness=0, cursor="hand2")
        canvas.pack()
        canvas.bind("<ButtonPress-1>", self._avatar_press)
        canvas.bind("<B1-Motion>", self._avatar_motion)
        canvas.bind("<ButtonRelease-1>", self._avatar_release)
        canvas.bind("<Button-3>", self._avatar_menu)
        canvas.bind("<Enter>", self._avatar_hover)
        canvas.bind("<Leave>", self._avatar_unhover)
        win.withdraw()
        self._avatar_win = win
        self._avatar_canvas = canvas
        self._draw_avatar()

    def show_avatar(self) -> None:
        """Shrink to the floating face; the bar hides, work continues."""
        if self._avatar_win is None:
            return
        self._avatar_visible = True
        self._avatar_win.deiconify()
        self._avatar_win.lift()
        self._draw_avatar()
        self.root.withdraw()

    def show_bar(self) -> None:
        """Bring the full bar back from avatar mode."""
        self._avatar_unhover()
        self._avatar_visible = False
        if self._avatar_win is not None:
            self._avatar_win.withdraw()
        self.root.deiconify()
        self.root.lift()
        self.entry.focus_set()

    def _set_avatar_state(self, state: str) -> None:
        self.avatar_state = state
        if self._avatar_visible:
            self._draw_avatar()

    def _avatar_press(self, event) -> None:
        self._avatar_drag = {
            "x": event.x_root, "y": event.y_root,
            "win_x": self._avatar_win.winfo_x(),
            "win_y": self._avatar_win.winfo_y(),
            "moved": False,
        }

    def _avatar_motion(self, event) -> None:
        drag = self._avatar_drag
        if not drag:
            return
        dx, dy = event.x_root - drag["x"], event.y_root - drag["y"]
        if abs(dx) + abs(dy) > 5:
            drag["moved"] = True
        if drag["moved"]:
            self._avatar_win.geometry(
                f"+{drag['win_x'] + dx}+{drag['win_y'] + dy}")
            self._avatar_unhover()

    def _avatar_release(self, _event) -> None:
        # A click (no real drag) opens the bar; a drag just moves the face.
        if not self._avatar_drag.get("moved"):
            self.show_bar()
        self._avatar_drag = {}

    def _avatar_menu(self, event) -> None:
        menu = tk.Menu(self._avatar_win, tearoff=0, bg=BG, fg=FG,
                       activebackground=ACCENT, activeforeground="#10201c",
                       font=FONT)
        menu.add_command(label="Bar kholo", command=self.show_bar)
        menu.add_command(label="Voice se bolo", command=self._avatar_voice)
        if self.worker and self.worker.is_alive():
            menu.add_command(label="Kaam roko", command=self.toggle_run)
        menu.add_separator()
        menu.add_command(label="DeskPilot band karo",
                         command=self.root.destroy)
        menu.tk_popup(event.x_root, event.y_root)

    def _avatar_voice(self) -> None:
        self.show_bar()
        if not self.recording:
            self.toggle_record()

    def _avatar_hover(self, _event) -> None:
        """Small status tooltip above the face."""
        self._avatar_unhover()
        tip = tk.Toplevel(self._avatar_win)
        tip.overrideredirect(True)
        tip.attributes("-topmost", True)
        tip.configure(bg=BG)
        tk.Label(tip, text=self.status.cget("text")[:80], bg=BG, fg=FG,
                 font=FONT_SMALL, padx=8, pady=4,
                 wraplength=240).pack()
        tip.update_idletasks()
        x = self._avatar_win.winfo_x() + AVATAR_SIZE - tip.winfo_width()
        y = self._avatar_win.winfo_y() - tip.winfo_height() - 6
        tip.geometry(f"+{max(0, x)}+{max(0, y)}")
        self._tooltip = tip

    def _avatar_unhover(self, _event=None) -> None:
        if self._tooltip is not None:
            self._tooltip.destroy()
            self._tooltip = None

    def _animate_avatar(self) -> None:
        self._anim_frame += 1
        if self._avatar_visible:
            self._draw_avatar()
        self.root.after(120, self._animate_avatar)

    def _draw_avatar(self) -> None:
        """Pixel-style face on canvas; expression follows avatar_state."""
        canvas = self._avatar_canvas
        if canvas is None:
            return
        c = canvas
        c.delete("all")
        frame = self._anim_frame
        state = self.avatar_state
        size = AVATAR_SIZE
        cx = cy = size // 2

        # State ring around the face.
        if state == "thinking":
            start = (frame * 36) % 360
            c.create_arc(3, 3, size - 3, size - 3, start=start, extent=100,
                         style="arc", outline=ACCENT, width=3)
            c.create_arc(3, 3, size - 3, size - 3, start=start + 180,
                         extent=60, style="arc", outline=ACCENT, width=3)
        elif state == "listening":
            pulse = 2 + int(2 * (1 + math.sin(frame / 2.2)))
            c.create_oval(pulse, pulse, size - pulse, size - pulse,
                          outline=ACCENT, width=3)
        elif state in ("alert", "error"):
            c.create_oval(3, 3, size - 3, size - 3,
                          outline=DANGER, width=3)
        elif state == "done":
            c.create_oval(3, 3, size - 3, size - 3,
                          outline=ACCENT, width=3)

        # Head: stepped pixel circle (rows of rectangles, no smooth oval).
        r = 30
        for row in range(-r, r + 1, 5):
            half = int(math.sqrt(max(0, r * r - row * row)))
            half -= half % 5
            c.create_rectangle(cx - half, cy + row, cx + half, cy + row + 5,
                               fill=FACE_BG, outline=FACE_BG)
        c.create_oval(cx - r, cy - r, cx + r, cy + r,
                      outline=FACE_EDGE, width=2)

        # Eyes (square pixels). Blink briefly every few seconds when idle.
        eye_y = cy - 10
        if state == "thinking":
            eye_y -= 4                      # looking up, thinking
        blink = state == "idle" and frame % 42 in (0, 1)
        for ex in (cx - 15, cx + 7):
            if state == "done":             # happy closed arcs
                c.create_arc(ex, eye_y, ex + 9, eye_y + 8, start=15,
                             extent=150, style="arc", outline=ACCENT,
                             width=3)
            elif state == "error":          # crossed eyes
                c.create_line(ex, eye_y, ex + 8, eye_y + 8,
                              fill=DANGER, width=3)
                c.create_line(ex + 8, eye_y, ex, eye_y + 8,
                              fill=DANGER, width=3)
            elif blink:
                c.create_rectangle(ex, eye_y + 4, ex + 8, eye_y + 6,
                                   fill=FG, outline=FG)
            else:
                h = 11 if state == "alert" else 9
                c.create_rectangle(ex, eye_y, ex + 8, eye_y + h,
                                   fill=FG, outline=FG)

        # Mouth per state.
        mouth_y = cy + 12
        if state == "listening":            # talking: mouth opens/closes
            open_h = 3 + int(4 * abs(math.sin(frame / 1.8)))
            c.create_oval(cx - 6, mouth_y, cx + 6, mouth_y + open_h + 4,
                          fill=ACCENT, outline=ACCENT)
        elif state == "thinking":           # flat line + moving dots
            c.create_rectangle(cx - 7, mouth_y + 3, cx + 7, mouth_y + 6,
                               fill=FG_DIM, outline=FG_DIM)
            for i in range(3):
                lit = (frame // 3) % 3 == i
                x = cx - 12 + i * 10
                c.create_rectangle(x, cy + r - 9, x + 5, cy + r - 4,
                                   fill=ACCENT if lit else FACE_EDGE,
                                   outline=ACCENT if lit else FACE_EDGE)
        elif state == "alert":              # small "o"
            c.create_oval(cx - 4, mouth_y, cx + 4, mouth_y + 8,
                          outline=DANGER, width=3)
        elif state == "error":              # flat, dim
            c.create_rectangle(cx - 7, mouth_y + 3, cx + 7, mouth_y + 6,
                               fill=DANGER, outline=DANGER)
        else:                               # idle / done: smile
            c.create_arc(cx - 11, mouth_y - 7, cx + 11, mouth_y + 9,
                         start=200, extent=140, style="arc",
                         outline=ACCENT, width=3)

    # ------------------------------------------------- thread -> UI bridge
    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "status":
                    self.set_status(payload)
                    if self.worker and self.worker.is_alive():
                        self._set_avatar_state("thinking")
                elif kind == "approve":
                    self._show_approval(payload)
                elif kind == "done":
                    self._run_finished(payload)
                elif kind == "voice_text":
                    self.recording = False
                    self.entry.delete(0, "end")
                    self.entry.insert(0, payload)
                    self.preview_scope()
                    self.mic_btn.configure(text="Mic", bg=BG_ENTRY, fg=FG)
                    self._set_avatar_state("idle")
                elif kind == "voice_error":
                    self.recording = False
                    self.set_status(payload, DANGER)
                    self.mic_btn.configure(text="Mic", bg=BG_ENTRY, fg=FG)
                    self._flash_avatar_error()
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    # ------------------------------------------------------------ approval
    def approve(self, action, description=None) -> bool:
        """Called from the agent thread for dangerous actions only."""
        self.ui_queue.put(("approve", action))
        return bool(self._approval_result.get())  # blocks agent thread

    def _flash_avatar_error(self) -> None:
        self._set_avatar_state("error")
        self.root.after(2500, lambda: self._set_avatar_state(
            "thinking" if self.worker and self.worker.is_alive()
            else "idle"))

    def _show_approval(self, action) -> None:
        self._set_avatar_state("alert")
        if self._avatar_visible:
            self.show_bar()   # approval must never hide behind the face
        popup = tk.Toplevel(self.root)
        popup.overrideredirect(True)
        popup.attributes("-topmost", True)
        popup.configure(bg=BG)
        w, h = 460, 200
        x = (popup.winfo_screenwidth() - w) // 2
        popup.geometry(f"+{x}+110")
        tk.Label(popup, text="Khatarnak action - ijazat dein?",
                 bg=BG, fg=DANGER, font=("Segoe UI", 11, "bold")).pack(pady=(12, 4))
        tk.Label(popup, text=describe_action(action), bg=BG, fg=FG,
                 font=FONT, wraplength=390).pack(padx=12)
        row = tk.Frame(popup, bg=BG)
        row.pack(pady=12)

        def answer(value: bool) -> None:
            self._set_avatar_state(
                "thinking" if self.worker and self.worker.is_alive()
                else "idle")
            self._approval_result.put(value)
            popup.destroy()

        tk.Button(row, text="No, roko", command=lambda: answer(False),
                  relief="flat", bg=BG_ENTRY, fg=FG, font=FONT,
                  padx=14, pady=4, cursor="hand2").pack(side="left", padx=6)
        tk.Button(row, text="Yes, karo", command=lambda: answer(True),
                  relief="flat", bg=DANGER, fg="#ffffff", font=FONT,
                  padx=14, pady=4, cursor="hand2").pack(side="left", padx=6)
        popup.protocol("WM_DELETE_WINDOW", lambda: answer(False))

        def check_stop():
            if self.stop_event.is_set():
                answer(False)
            else:
                popup.after(100, check_stop)
        check_stop()

    # ------------------------------------------------------------ run/stop
    def preview_scope(self, event=None):
        if self.recording or (self.worker and self.worker.is_alive()):
            return
        from navigation import extract_text
        if (os.getenv("PROVIDER", "").strip().lower() == "muse" and
                extract_text(self.entry.get().strip()) is not None):
            self.set_status("Notepad only: blank editor + text Muse ko jayega. Review karke Start dabao.")
        else:
            self.set_status("Desktop mode: screen aur controls share honge. Review karke Start dabao.")

    def toggle_pause(self):
        self.pause.toggle()
        self.pause_btn.configure(text="Resume" if self.pause.active else "Pause")
        self.set_status("Paused. Pending reply discard hoga." if self.pause.active else "Resuming...")

    def toggle_run(self) -> None:
        if self.worker and self.worker.is_alive():
            self.stop_event.set()
            self.set_status("Rok raha hu... current step khatm hote hi rukega.")
            self.run_btn.configure(state="disabled")
            return
        if self.recording:
            return
        task = self.entry.get().strip()
        if not task:
            self.set_status("Pehle task likho ya Mic se bolo.", DANGER)
            return
        self.stop_event = threading.Event()
        self.pause = Pause()
        self.pause_btn.configure(state="normal")
        self.mic_btn.configure(state="disabled")
        self.run_btn.configure(text="Stop", bg=DANGER, fg="#ffffff")
        self.entry.configure(state="disabled")
        self.set_status(f"Chal raha hai: {task}")
        self._set_avatar_state("thinking")
        self.worker = threading.Thread(target=self._run_agent, args=(task,),
                                       daemon=True)
        self.worker.start()

    def _run_agent(self, task: str) -> None:
        self.last_error = ""
        try:
            import agent  # local module; core may still be refactoring
            result = agent.run(task, on_step=self._on_step,
                               approve=self.approve,
                               stop_event=self.stop_event, pause=getattr(self, 'pause', None))
            if self.stop_event.is_set():
                self.ui_queue.put(("done", "Rok diya."))
                return
            ok = result == 0
            self.ui_queue.put(("done", "Ho gaya." if ok else
                               self.last_error or "Task pura nahi hua."))
        except Exception as exc:  # noqa: BLE001 - show, never crash the bar
            self.ui_queue.put(("done", f"Error: {exc}"))

    def _on_step(self, step) -> None:
        if isinstance(step, dict):
            text = step.get("message") or step.get("description") or step.get("type", "")
            if step.get("type") == "error":
                self.last_error = text
            num = step.get("step")
            text = f"Step {num}: {text}" if num else text
        else:
            text = str(step)
        self.ui_queue.put(("status", text))

    def _run_finished(self, message: str) -> None:
        self.set_status(message)
        self.pause_btn.configure(state="disabled", text="Pause")
        self.mic_btn.configure(state="normal")
        self.run_btn.configure(text="Start", bg=ACCENT, fg="#10201c",
                               state="normal")
        self.entry.configure(state="normal")
        self.entry.focus_set()
        ok = message.startswith("Ho gaya")
        if os.name == "nt" and os.getenv("VOICE_STATUS") == "1":
            threading.Thread(target=speak_status, args=(ok,), daemon=True).start()
        self._set_avatar_state("done" if ok else "error")
        self.root.after(3000, lambda: self._set_avatar_state(
            "idle" if not (self.worker and self.worker.is_alive())
            else self.avatar_state))

    # ------------------------------------------------------------ voice
    def toggle_record(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        if self.recording:
            self._record_stop.set()  # second click = stop & transcribe
            self.mic_btn.configure(text="...")
            self.set_status("Sun liya, samajh raha hu...")
            self._set_avatar_state("thinking")
            return
        self.recording = True
        self._record_stop = threading.Event()
        self.mic_btn.configure(text="Stop", bg=DANGER, fg="#ffffff")
        self.set_status("Boliye... ho jaye to Mic dobara dabao.")
        self._set_avatar_state("listening")
        threading.Thread(target=self._record_and_transcribe,
                         daemon=True).start()

    def _record_and_transcribe(self) -> None:
        try:
            import numpy as np
            import sounddevice as sd
            import speech_recognition as sr
        except ImportError:
            self.ui_queue.put(("voice_error",
                               "Voice library nahi mili. Chalao: pip install "
                               "-r requirements.txt  (ya Win+H dictation use karo)"))
            return
        try:
            frames: list = []

            def callback(indata, _frames, _time, _status):
                frames.append(indata.copy())

            with sd.InputStream(samplerate=SAMPLE_RATE, channels=1,
                                dtype="int16", callback=callback):
                self._record_stop.wait(MAX_RECORD_SECONDS)
            if not frames:
                raise RuntimeError("kuch suna nahi")
            raw = np.concatenate(frames).tobytes()
            audio = sr.AudioData(raw, SAMPLE_RATE, 2)
            text = sr.Recognizer().recognize_google(audio, language=os.getenv("VOICE_LANGUAGE", "en-IN"))
            self.ui_queue.put(("voice_text", text))
        except Exception as exc:  # noqa: BLE001
            name = type(exc).__name__
            if name == "UnknownValueError":
                msg = "Awaaz samajh nahi aayi. Thoda saaf/paas se bolkar dobara try karo."
            elif name == "RequestError":
                msg = "Voice service tak nahi pahuncha - internet check karo."
            elif "PortAudio" in str(exc) or "device" in str(exc).lower():
                msg = "Mic nahi mila. Mic jodo / Windows mic permission check karo."
            else:
                msg = f"Voice error: {exc}"
            self.ui_queue.put(("voice_error", msg))


def main() -> None:
    import agent
    agent.load_env()
    root = tk.Tk()
    root.title("DeskPilot")
    DeskPilotBar(root)
    root.mainloop()


if __name__ == "__main__":
    main()
