"""Drawing and layout for the two sizes of the floating command bar."""
import math
import tkinter as tk
from PIL import Image, ImageDraw, ImageTk

KEY = "#010203"
PAPER = "#545454"
INK = "#dedede"
SLATE = "#d4d4d4"
BLUE = "#4dacdd"
RED = "#d83447"


def surface(widget, width, height, radius):
    # Supersample the rim. Keep pixels outside it fully transparent on Windows.
    s = 3
    im = Image.new("RGB", (width*s, height*s), BLUE)
    draw = ImageDraw.Draw(im)
    for inset, color in [(0, BLUE), (3, PAPER)]:
        n = inset*s
        draw.rounded_rectangle((n,n,width*s-1-n,height*s-1-n),
                               radius=(radius-inset)*s, fill=color)
    im = im.resize((width,height), Image.Resampling.LANCZOS)
    mask = Image.new("1", (width,height))
    ImageDraw.Draw(mask).rounded_rectangle((0,0,width-1,height-1), radius, fill=1)
    im = Image.composite(im, Image.new("RGB", im.size, KEY), mask)
    widget.skin = ImageTk.PhotoImage(im, master=widget)
    widget.create_image(0, 0, image=widget.skin, anchor="nw")


def glyph(name, hover=False, disabled=False):
    im = Image.new("RGB", (144,144), PAPER)
    d = ImageDraw.Draw(im)
    color = SLATE if disabled else INK
    if name in ("Start", "Stop"):
        fill = RED if name == "Stop" else ("#1888c0" if hover else BLUE)
        d.ellipse((6,6,138,138), fill=fill)
        color = "white"
    elif hover:
        d.ellipse((6,6,138,138), fill="#696969")
    if name == "Mic":
        d.rounded_rectangle((58,32,86,79),14,outline=color,width=7)
        d.arc((44,39,100,96),0,180,fill=color,width=7)
        d.line((72,94,72,110),fill=color,width=7)
        d.line((58,110,86,110),fill=color,width=7)
    elif name == "Start":
        d.line((72,104,72,42),fill=color,width=9)
        d.line((45,69,72,42,99,69),fill=color,width=9,joint="curve")
    elif name == "Stop":
        d.rounded_rectangle((48,48,96,96),6,fill=color)
    elif name == "Pause":
        for x in (49,80):
            d.rounded_rectangle((x,44,x+14,100),6,fill=color)
    elif name == "Resume":
        d.polygon([(52,39),(105,72),(52,105)],fill=color)
    elif name == "Close":
        for y in (52,92):
            d.line((52,y,92,144-y),fill=color,width=7)
    else:
        for x in (48,72,96):
            d.ellipse((x-6,66,x+6,78),fill=color)
    size = 32 if name == "Mic" else 36
    return im.resize((size,size),Image.Resampling.LANCZOS)


class Icon(tk.Button):
    def __init__(self, parent, name, command):
        super().__init__(parent, text=name, command=command, cursor="hand2",
                         bg=PAPER, activebackground=PAPER, relief="flat",
                         borderwidth=0, highlightthickness=0, padx=0, pady=0)
        self.hover = False
        self.bind("<Enter>", lambda e: self.paint(True))
        self.bind("<Leave>", lambda e: self.paint(False))
        self.paint(False)

    def paint(self, hover):
        self.hover = hover
        self.icon = ImageTk.PhotoImage(glyph(self["text"], hover, self["state"] == "disabled"), master=self)
        super().configure(image=self.icon)

    def configure(self, **options):
        for key in ("bg", "fg"):
            options.pop(key, None)
        super().configure(**options)
        self.paint(self.hover)


def pulse(canvas, x, y, state, frame):
    canvas.delete("pulse")
    color = {"error":RED,"alert":RED,"done":"#008765"}.get(state, BLUE)
    for i, base in enumerate((4,8,12,7,4)):
        h = base
        if state in ("listening","thinking"):
            h = 3 + 9*abs(math.sin(i*.8+frame*.45))
        left = x+(i-2)*5
        canvas.create_line(left,y-h,left,y+h,width=3,fill=color,
                           capstyle="round",tags="pulse")


class CommandBar:
    def build_panel(self):
        root = self.root
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=KEY)
        if root.tk.call("tk", "windowingsystem") == "win32":
            root.attributes("-transparentcolor", KEY)
        self.panel_width = min(540, root.winfo_screenwidth()-12)
        self.center = root.winfo_screenwidth()//2
        self.top = 23
        self.panel = tk.Canvas(root,bg=KEY,highlightthickness=0)
        self.compact = tk.Canvas(root,bg=KEY,highlightthickness=0,cursor="hand2")
        surface(self.compact,300,45,22)
        self.compact.create_text(19,22,text="Control computer",anchor="w",
                                 font=("Segoe UI Semibold",-16),fill="#d9d9d9")

        Icon(self.compact,"Mic",self.open_voice).place(x=262,y=7,width=30,height=30)
        w = self.panel_width
        surface(self.panel,w,104,26)
        self.panel.create_line(20,60,w-20,60,fill="#686868")
        self.entry = tk.Entry(self.panel, bg=PAPER,fg=INK,insertbackground=BLUE,
                              disabledbackground=PAPER,disabledforeground=SLATE,
                              font=("Segoe UI",-16),bd=0,highlightthickness=0)
        self.entry.place(x=54,y=14,width=w-164,height=34)
        self.entry.bind("<Return>",lambda e: None if self.small else self.toggle_run())
        self.entry.bind("<KeyRelease>",self.preview_scope)
        self.hint = tk.Label(self.panel,text="What should I do?",font=("Segoe UI",-16),
                             bg=PAPER,fg="#d4d4d4",cursor="xterm",anchor="w")
        self.hint.bind("<Button-1>",lambda e:self.focus_input())
        self.draft = tk.StringVar(master=root)
        self.entry.configure(textvariable=self.draft)
        self.draft.trace_add("write",lambda *_: self.hint.place_forget() if self.draft.get() else self.sync_controls())
        self.mic_btn = Icon(self.panel,"Mic",self.toggle_record)
        self.pause_btn = Icon(self.panel,"Pause",self.toggle_pause)
        self.run_btn = Icon(self.panel,"Start",self.toggle_run)
        self.run_btn.place(x=w-51,y=12,width=36,height=36)
        self.status = tk.Label(self.panel,bg=PAPER,fg=SLATE,font=("Segoe UI",-12),
                               text="Type or use the microphone",anchor="w")
        self.status.place(x=20,y=67,width=w-102,height=25)
        Icon(self.panel,"Close",self.collapse).place(x=w-46,y=63,width=36,height=36)
        Icon(self.panel,"Menu",self.menu).place(x=w-80,y=63,width=36,height=36)
        for widget in (self.compact,self.panel,self.status):
            widget.bind("<ButtonPress-1>",self.grab_panel)
            widget.bind("<B1-Motion>",self.move_panel)
            widget.bind("<ButtonRelease-1>",self.release_panel)
            widget.bind("<Button-3>",lambda e:self.menu())
        root.bind("<Escape>",lambda e:self.collapse())
        root.bind("<Control-d>",lambda e:self.open_voice())
        self.sync_controls()
        self.resize(True)

    def sync_controls(self):
        self.mic_btn.place_forget()
        self.pause_btn.place_forget()
        button = self.pause_btn if self.run_btn["text"] == "Stop" else self.mic_btn
        button.place(x=self.panel_width-96,y=12,width=36,height=36)
        if self.entry.get() or self.recording:
            self.hint.place_forget()
        else:
            self.hint.place(x=54,y=14,width=self.panel_width-164,height=34)

    def focus_input(self):
        self.hint.place_forget()
        self.entry.focus_force()

    def resize(self, compact):
        self.small = compact
        self.panel.place_forget()
        self.compact.place_forget()
        w,h = (300,45) if compact else (self.panel_width,104)
        self.position(w,h)
        canvas = self.compact if compact else self.panel
        canvas.place(x=0,y=0,width=w,height=h)
        self.draw_state()
        if compact:
            self.compact.focus_set()
        else:
            self.entry.focus_force()

    def draw_state(self):
        if self.small:
            return
        pulse(self.panel,29,30,
              self.avatar_state,self._anim_frame)

    def position(self,w,h):
        x = max(0,min(self.center-w//2,self.root.winfo_screenwidth()-w))
        y = max(0,min(self.top,self.root.winfo_screenheight()-h))
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def grab_panel(self,e):
        self.origin = (e.x_root,e.y_root,self.root.winfo_x()+self.root.winfo_width()//2,
                       self.root.winfo_y())
        self.moved = False

    def move_panel(self,e):
        x,y,c,t = self.origin
        if abs(e.x_root-x)+abs(e.y_root-y)>4:
            self.moved = True
            self.center,self.top = c+e.x_root-x,t+e.y_root-y
            self.position(self.root.winfo_width(),self.root.winfo_height())

    def release_panel(self,e):
        if self.small and not self.moved:
            self.resize(False)

    def open_voice(self):
        self.resize(False)
        self.toggle_record()
        return "break"

    def collapse(self):
        if self.worker and self.worker.is_alive():
            self.toggle_run()
        elif self.recording:
            self.toggle_record()
        else:
            self.resize(True)

    def menu(self):
        m = tk.Menu(self.root,tearoff=False,font=("Segoe UI",10))
        m.add_command(label="Open DeskPilot",command=lambda:self.resize(False))
        m.add_command(label="Floating avatar",command=self.show_avatar)
        m.add_separator()
        m.add_command(label="Quit DeskPilot",command=self.quit_panel)
        m.tk_popup(*self.root.winfo_pointerxy())

    def quit_panel(self):
        self.stop_event.set()
        self.root.destroy()
