"""The sidebar window."""

import ctypes
import queue
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.filedialog
import traceback
import urllib.error
from datetime import datetime
from functools import partial
from pathlib import Path

from agent import (
    CONFIG_FILE,
    FAST_MODEL,
    SMART_MODEL,
    Agent,
    AgentError,
    Cancelled,
    load_config,
    save_setting,
)
from dictation import dictate, wants_to_stop
from screen import ScreenError, Window, current_window
from voice import MICROPHONE_HELP, Voice, VoiceError


HERE = Path(__file__).resolve().parent
BG, PANEL, FG, DIM = "#17181c", "#24262d", "#ececf1", "#9a9ca8"
ACCENT, GREEN, RED = "#3b5bdb", "#2b8a3e", "#c92a2a"
FONT = "Nirmala UI" if sys.platform == "win32" else "FreeSans"
STRIP = 44
AUTOPILOT_ON = "🤖 खुद करो: चालू। काम बताइए, मैं पूरा करके बताऊँगा। भेजने, हटाने, पैसे और कमांड से पहले ही पूछूँगा।"
AUTOPILOT_OFF = "🤖 खुद करो: बंद। अब हर बदलाव से पहले पूछूँगा।"
TOOL_NAMES = {
    "list_folder": "फ़ोल्डर देख रहा हूँ",
    "find_files": "फ़ाइल ढूँढ रहा हूँ",
    "read_file": "फ़ाइल पढ़ रहा हूँ",
    "write_file": "फ़ाइल लिखना",
    "move_files": "फ़ाइलें जमाना",
    "delete_files": "Recycle Bin में डालना",
    "open_file": "फ़ाइल खोलना",
    "open_app": "ऐप खोलना",
    "run_command": "कमांड चलाना",
    "web_search": "इंटरनेट पर खोज रहा हूँ",
    "news_search": "ताज़ा खबरें देख रहा हूँ",
    "ask_claude": "Claude से पूछ रहा हूँ (कुछ मिनट लग सकते हैं)",
    "look_at_picture": "फ़ोटो देख रहा हूँ",
    "look_at_screen": "स्क्रीन देखना",
    "read_page": "वेब पेज पढ़ रहा हूँ",
    "open_website": "वेबसाइट खोलना",
    "list_windows": "खुली विंडो देख रहा हूँ",
    "read_window": "विंडो पढ़ रहा हूँ",
    "click": "क्लिक करना",
    "click_on_screen": "माउस से क्लिक करना",
    "scroll": "स्क्रॉल करना",
    "type_text": "टाइप करना",
    "press_keys": "बटन दबाना",
    "add_routine": "अपने-आप वाला काम बनाना",
    "list_routines": "अपने-आप वाले काम देखना",
    "remove_routine": "अपने-आप वाला काम हटाना",
    "bot_checkup": "बॉट की रिपोर्टें परख रहा हूँ",
    "ad_checkup": "ऐड का हिसाब कर रहा हूँ",
    "trading_bot": "ट्रेडिंग बॉट देख रहा हूँ",
}


def work_area(root: tk.Tk) -> tuple[int, int, int, int]:
    """The screen without the taskbar."""
    if sys.platform == "win32":
        from ctypes import wintypes

        rect = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right, rect.bottom
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


class Question:
    def __init__(self, title: str, details: str):
        self.title, self.details = title, details
        self.answer = False
        self.done = threading.Event()


class Job:
    """One message being worked on. Stopping it makes the window ignore it from then on."""

    def __init__(self, app: "App", kind: str, text: str = ""):
        self.app, self.kind, self.text = app, kind, text
        self.stopped = threading.Event()
        self.question: Question | None = None

    def emit(self, kind: str, data=None) -> None:
        self.app.events.put((self, kind, data))

    def ask(self, title: str, details: str) -> bool:
        question = Question(title, details)
        self.emit("ask", question)
        while not question.done.wait(0.2):
            if self.stopped.is_set():
                return False
        return question.answer

    def run(self) -> None:
        agent = self.app.agent
        agent.emit, agent.tools.ask = self.emit, self.ask
        agent.cancelled = agent.tools.cancelled = self.stopped.is_set
        try:
            if self.kind == "prepare":
                agent.prepare()
                self.emit("ready")
            elif self.kind == "listen":
                status = partial(self.emit, "status")
                heard = self.app.voice.listen(status, self.stopped.is_set)
                self.emit("heard", heard)
            elif self.kind == "dictate":
                dictate(self.app.voice, self.app.target, self.emit, self.stopped.is_set)
            else:
                work = agent.discuss if self.kind == "team" else agent.chat
                self.emit("history", work(self.app.history, self.text))
                if agent.speed:
                    self.emit("speed", f"रफ़्तार: {agent.speed:.0f} टोकन/सेकंड")
        except Cancelled:
            pass
        except (AgentError, VoiceError, ScreenError, urllib.error.URLError, OSError) as error:
            self.emit("error", str(error))
        except Exception as error:  # a crash must not leave the window waiting forever
            self.emit("error", f"{type(error).__name__}: {error}")
        self.emit("end")


class App:
    def __init__(self, root: tk.Tk, config: dict):
        self.root, self.config = root, config
        self.events: queue.Queue = queue.Queue()
        self.history: list[dict] = []
        self.last_answer = ""
        self.job: Job | None = None
        self.voice = Voice(CONFIG_FILE.parent / "voice")
        self.speaking = False
        self.talking = False  # a conversation: listen again after every answer
        self.silences = 0
        self.target: Window | None = None  # where the user worked last
        self.speed = ""
        self.new_agent()
        self.scale = root.winfo_fpixels("1i") / 96
        self.build()
        self.dock()
        self.start("prepare")
        root.after(50, self.poll)
        root.after(5000, self.run_routine)
        if sys.platform == "win32":
            self.watch_window()

    def new_agent(self) -> None:
        # Every job gets its own Agent, so a stopped one cannot touch the next.
        known = getattr(self, "agent", None)
        self.agent = Agent(self.config, None, None)
        if known:
            self.agent.tools.user_text = known.tools.user_text
            self.agent.tools.known_urls = set(known.tools.known_urls)

    # -- window -----------------------------------------------------------

    def button(self, parent, text, command, color=PANEL, **options) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=color,
            fg=FG,
            activebackground=ACCENT,
            activeforeground=FG,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=10,
            pady=4,
            font=(FONT, 10),
            cursor="hand2",
            **options,
        )

    def text_box(self, parent, height: int, bg: str = PANEL) -> tk.Text:
        return tk.Text(
            parent,
            height=height,
            width=1,
            wrap="word",
            bg=bg,
            fg=FG,
            insertbackground=FG,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=10,
            pady=8,
            font=(FONT, 11),
        )

    def build(self) -> None:
        root = self.root
        root.title("साथी")
        root.configure(bg=BG)
        root.overrideredirect(True)
        root.attributes("-topmost", True)

        self.strip = self.button(root, "◀\n\nसाथी", self.toggle, ACCENT)
        self.main = tk.Frame(root, bg=BG)

        top = tk.Frame(self.main, bg=BG)
        top.pack(fill="x", padx=8, pady=6)
        tk.Label(top, text="साथी", bg=BG, fg=FG, font=(FONT, 13, "bold")).pack(side="left")
        for text, command in (
            ("✕", self.close),
            ("—", self.toggle),
            ("⚙", self.settings),
            ("⚡", self.change_model),
            ("🤖", self.change_autopilot),
            ("👥 टीम", self.ask_team),
            ("कॉपी", self.copy),
            ("नई चैट", self.reset),
        ):
            self.button(top, text, command).pack(side="right", padx=2)

        bottom = tk.Frame(self.main, bg=BG)
        bottom.pack(side="bottom", fill="x", padx=8, pady=8)
        self.status = tk.Label(bottom, bg=BG, fg=DIM, anchor="w", font=(FONT, 9))
        self.status.pack(fill="x")
        self.entry = self.text_box(bottom, 3)
        self.entry.pack(fill="x", pady=4)
        self.entry.bind("<Return>", self.on_enter)
        buttons = tk.Frame(bottom, bg=BG)
        buttons.pack(fill="x")
        self.mic_button = self.button(buttons, "🎤 बात करें", self.listen)
        self.mic_button.pack(side="left", padx=(0, 4))
        self.button(buttons, "⌨", self.dictate).pack(side="left", padx=(0, 4))
        self.button(buttons, "📎", self.attach).pack(side="left", padx=(0, 4))
        self.send_button = self.button(buttons, "भेजें", self.send_or_stop, ACCENT)
        self.send_button.pack(side="left", expand=True, fill="x")

        self.panel = tk.Frame(self.main, bg=PANEL)
        self.question_title = tk.Label(
            self.panel, bg=PANEL, fg=FG, font=(FONT, 11, "bold"), justify="left", anchor="w"
        )
        self.question_title.pack(fill="x", padx=10, pady=(8, 0))
        self.question_details = self.text_box(self.panel, 9, BG)
        self.question_details.pack(fill="x", padx=10, pady=6)
        row = tk.Frame(self.panel, bg=PANEL)
        row.pack(fill="x", padx=10, pady=(0, 8))
        self.yes = self.button(row, "हाँ, करो", lambda: self.answer(True), GREEN)
        self.yes.pack(side="left", expand=True, fill="x", padx=(0, 4))
        self.no = self.button(row, "नहीं", lambda: self.answer(False), RED)
        self.no.pack(side="left", expand=True, fill="x")

        self.bottom = bottom
        self.log = self.text_box(self.main, 1, BG)
        self.log.pack(fill="both", expand=True)
        self.log.tag_config("user", background=PANEL, lmargin1=40, lmargin2=40, spacing1=8)
        self.log.tag_config("agent", spacing1=8)
        self.log.tag_config("info", foreground=DIM, font=(FONT, 9))
        self.log.tag_config("error", foreground="#ff8787")
        self.log.configure(state="disabled")
        self.write("नमस्ते! बताइए, क्या करना है?\n", "agent")

        self.open = True
        self.main.pack(fill="both", expand=True)
        root.after(300, self.entry.focus_force)

    def dock(self) -> None:
        left, top, right, bottom = work_area(self.root)
        width = int((self.config["width"] if self.open else STRIP) * self.scale)
        x = left if self.config["side"] == "left" else right - width
        self.root.geometry(f"{width}x{bottom - top}+{x}+{top}")
        self.question_title.configure(wraplength=max(width - 40, 100))

    def toggle(self) -> None:
        self.open = not self.open
        if self.open:
            self.strip.pack_forget()
            self.main.pack(fill="both", expand=True)
            self.entry.focus_force()
        else:
            self.main.pack_forget()
            self.strip.pack(fill="both", expand=True)
        self.dock()

    def write(self, text: str, tag: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text, tag)
        self.log.configure(state="disabled")
        self.log.see("end")

    # -- buttons ----------------------------------------------------------

    def close(self) -> None:
        if self.job:
            self.job.stopped.set()
        self.root.destroy()

    def settings(self) -> None:
        if sys.platform == "win32":
            subprocess.Popen(["notepad.exe", str(CONFIG_FILE)])
        self.write(f"\nसेटिंग: {CONFIG_FILE}\nसेव करके ऐप बंद करें और फिर चलाएँ।\n", "info")

    def copy(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(self.last_answer)
        self.status.configure(text="आख़िरी जवाब कॉपी हो गया")

    def reset(self) -> None:
        self.stop()
        self.history = []
        self.agent = Agent(self.config, None, None)
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.write("नई चैट। बताइए, क्या करना है?\n", "agent")

    def on_enter(self, event) -> str | None:
        if event.state & 1:  # Shift+Enter makes a new line
            return None
        if not self.job:
            self.send_or_stop()
        return "break"

    def send_or_stop(self) -> None:
        if self.job:
            self.stop()
            self.write("\nरोक दिया।\n", "info")
            return
        text = self.entry.get("1.0", "end").strip()
        if text:
            self.entry.delete("1.0", "end")
            self.submit(text, speaking=False)

    def submit(self, text: str, speaking: bool, kind: str = "chat") -> None:
        """Questions that were spoken are also answered aloud."""
        self.voice.hush()
        self.speaking = speaking or self.talking
        self.write(f"\n{text}\n", "user")
        self.start(kind, text)

    def ask_team(self) -> None:
        """Two agents talk about the goal in the text box."""
        if self.job:
            return
        goal = self.entry.get("1.0", "end").strip()
        if not goal:
            self.write("\n👥 नीचे अपना लक्ष्य लिखें, फिर टीम दबाएँ।\n", "info")
            return
        self.entry.delete("1.0", "end")
        self.submit(goal, speaking=False, kind="team")

    def listen(self) -> None:
        if not self.job:
            if not self.voice.folder.exists():
                self.write("\nपहली बार आवाज़ के लिए लगभग 630 MB डाउनलोड होगा।\n", "info")
            self.talking = True
            self.silences = 0
            self.start("listen")

    def watch_window(self) -> None:
        self.target = current_window() or self.target
        self.root.after(400, self.watch_window)

    def dictate(self) -> None:
        """Types what is said into the window that was used before this button was pressed."""
        if not self.job:
            self.write('\n⌨ बोलिए, मैं टाइप करता हूँ। बंद करने के लिए "बस" बोलें।\n', "info")
            self.start("dictate")

    def change_model(self) -> None:
        if self.job:
            self.status.configure(text="पहले यह काम पूरा होने दें")
            return
        model = SMART_MODEL if self.config["model"] == FAST_MODEL else FAST_MODEL
        self.config["model"] = model
        save_setting("model", model)
        kind = "तेज़" if model == FAST_MODEL else "ज़्यादा समझदार, पर धीमा"
        self.write(f"\nअब {kind} मॉडल: {model}\n", "info")
        self.start("prepare")

    def change_autopilot(self) -> None:
        if self.job:
            return
        on = self.agent.config["autopilot"] = not self.agent.config["autopilot"]
        save_setting("autopilot", on)
        self.write(f"\n{AUTOPILOT_ON if on else AUTOPILOT_OFF}\n", "info")

    # -- work -------------------------------------------------------------

    def start(self, kind: str, text: str = "") -> None:
        self.new_agent()
        self.last_answer = "" if kind in ("chat", "team") else self.last_answer
        self.answering = False
        self.agent.spoken = self.speaking
        self.job = Job(self, kind, text)
        self.send_button.configure(text="रोकें", bg=RED)
        self.status.configure(text="तैयार हो रहा हूँ…" if kind == "prepare" else "सोच रहा हूँ…")
        threading.Thread(target=self.job.run, daemon=True).start()

    def stop(self) -> None:
        self.voice.hush()
        self.talking = False
        if self.job:
            self.job.stopped.set()
            self.finish()

    def finish(self) -> None:
        self.job = None
        self.panel.pack_forget()
        self.send_button.configure(text="भेजें", bg=ACCENT)
        self.status.configure(text="")

    def answer(self, value: bool) -> None:
        if self.job and self.job.question:
            question, self.job.question = self.job.question, None
            self.panel.pack_forget()
            self.write(f"{'✔ हाँ' if value else '✖ नहीं'}: {question.title}\n", "info")
            question.answer = value
            question.done.set()

    def show_question(self, question: Question) -> None:
        self.job.question = question
        if not self.open:
            self.toggle()
        if self.speaking:
            self.voice.say(question.title, last=True)
        self.question_title.configure(text=question.title)
        self.question_details.configure(state="normal")
        self.question_details.delete("1.0", "end")
        self.question_details.insert("1.0", question.details)
        self.question_details.configure(state="disabled")
        self.panel.pack(side="bottom", fill="x", padx=8, before=self.log)
        self.status.configure(text="आपके जवाब का इंतज़ार है")

    def handle(self, kind: str, data) -> None:  # noqa: C901
        if kind == "text":
            if not self.answering:
                self.answering = True
                self.last_answer = ""
                self.write("\n", "agent")
            self.last_answer += data
            if self.speaking:
                self.voice.say(data)
            self.write(data, "agent")
        elif kind == "speaker":
            self.answering = False
            self.write(f"\n👤 {data}\n", "info")
        elif kind == "tool":
            self.answering = False
            self.write(f"\n• {TOOL_NAMES.get(data, data)}", "info")
        elif kind == "tool_done":
            reason = data.removeprefix("ERROR: ")[:160]
            self.write(" ✓\n" if data == "ok" else f" ✗ नहीं हुआ: {reason}\n", "info")
            self.status.configure(text="सोच रहा हूँ…")
        elif kind == "ask":
            self.write("\n", "info")
            self.show_question(data)
            if self.speaking:
                self.voice.say(f"{data.title} स्क्रीन पर हाँ या नहीं दबाइए।", last=True)
        elif kind == "status":
            self.status.configure(text=data)
        elif kind == "history":
            self.history = data
            if self.speaking:
                self.voice.say("", last=True)
            self.write("\n", "agent")
        elif kind in ("info", "error"):
            self.write(f"\n{data}\n", kind)
            if kind == "error" and self.talking:
                self.talking = False
                self.voice.say("कुछ गड़बड़ हुई। स्क्रीन पर देखिए।", last=True)
        elif kind == "ready":
            self.write("\nतैयार हूँ।\n", "info")
            if self.agent.config["autopilot"]:
                self.write(f"{AUTOPILOT_ON}\n", "info")
        elif kind == "heard":
            self.finish()
            self.heard(data)
        elif kind == "speed":
            self.speed = data
        elif kind == "end":
            self.finish()
            self.status.configure(text=self.speed)
            if self.talking:
                self.listen_again()

    def heard(self, text: str) -> None:
        self.silences = 0 if text else self.silences + 1
        if wants_to_stop(text):
            self.talking = False
            self.write(f"\n{text}\n", "user")
            self.write("\nठीक है।\n", "agent")
            self.voice.say("ठीक है।", last=True)
        elif text:
            self.submit(text, speaking=True)
        elif self.silences < 2:
            self.start("listen")
        else:
            self.talking = False
            self.write("\nकुछ सुनाई नहीं दिया, इसलिए बातचीत रोक दी।\n", "info")
            self.write(f"{MICROPHONE_HELP}\n", "info")

    def listen_again(self) -> None:
        """Once the answer has been spoken, so that it does not hear itself."""
        if not self.talking or self.job:
            return
        if self.voice.busy:
            self.status.configure(text="बोल रहा हूँ… (बीच में बोलना हो तो 🎤 दबाएँ)")
            self.root.after(200, self.listen_again)
        else:
            self.start("listen")

    def attach(self) -> None:
        path = tkinter.filedialog.askopenfilename(parent=self.root, title="फ़ोटो या फ़ाइल चुनें")
        if path:
            self.entry.insert("end", f'\n"{Path(path)}"')
            self.entry.focus_force()

    def run_routine(self) -> None:
        """Every 20 seconds: start an automatic task that is due, if nothing else is going on."""
        self.root.after(20_000, self.run_routine)
        if self.job or self.entry.get("1.0", "end").strip():
            return
        try:
            routine = self.agent.tools.routines.take_due(datetime.now().astimezone())
        except (OSError, ValueError, KeyError) as error:
            self.status.configure(text=f"अपने-आप वाले काम नहीं पढ़ पाया: {error}")
            return
        if routine:
            self.write(f"\n⏰ {routine['time']} का काम\n", "info")
            self.submit(routine["task"], speaking=False)

    def poll(self) -> None:
        while not self.events.empty():
            job, kind, data = self.events.get()
            if job is self.job:  # the job may change while its events are handled
                self.handle(kind, data)
        self.root.after(50, self.poll)


def main() -> None:
    if sys.platform == "win32":
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root = tk.Tk()
    App(root, load_config())
    root.update()
    (HERE / "started.txt").write_text("ok")  # tells start.bat that the window is up
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:  # there is no console, so start.bat shows this file instead
        (HERE / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
        raise
