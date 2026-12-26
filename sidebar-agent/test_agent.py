"""Run with: python -m unittest   (uses a fake Ollama and a fake Freqtrade)"""

import hashlib
import io
import json
import shutil
import sys
import tarfile
import tempfile
import threading
import unittest
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import agent as agent_module
import checkup
import claude_link
import dictation
import screen
import tools
import voice
from agent import DEFAULTS, Agent, AgentError, Cancelled, trim
from routines import Routines
from speaking import number_words, to_hindi, word_sounds
from tools import Tools, html_to_text
from voice import SpeechEnd, speakable, split_sentences


class FakeServer(BaseHTTPRequestHandler):
    replies: list = []
    requests: list = []
    models: list = []
    crash = False

    def log_message(self, *args):
        pass

    def send(self, *parts):
        self.send_response(200)
        self.end_headers()
        for part in parts:
            self.wfile.write(json.dumps(part).encode() + b"\n")

    def do_GET(self):
        self.requests.append((self.path, dict(self.headers)))
        bot = "/api/v1/" in self.path
        self.send({"trade_count": 7} if bot else {"models": self.models})

    def do_POST(self):
        if self.crash:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b'{"error":"CUDA error: shared object initialization failed"}')
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.requests.append((self.path, body))
        self.send(*self.replies.pop(0))


def call(name, **arguments):
    message = {"content": "", "tool_calls": [{"function": {"name": name, "arguments": arguments}}]}
    return [{"message": message}, {"message": {"content": ""}, "done": True}]


def say(*words):
    return [{"message": {"content": word}} for word in words] + [{"done": True}]


class Base(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeServer)
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        FakeServer.replies, FakeServer.requests, FakeServer.models = [], [], []
        url = f"http://127.0.0.1:{self.server.server_port}"
        bot = {"url": url, "username": "u", "password": "p"}
        self.config = {**DEFAULTS, "ollama_url": url, "freqtrade": bot, "autopilot": False}
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.asked, self.answer = [], True
        self.tools = Tools(self.config, self.ask)

    def ask(self, title, details):
        self.asked.append(details)
        return self.answer


class AgentTest(Base):
    def agent(self):
        self.events = []
        return Agent(self.config, lambda *event: self.events.append(event), self.ask)

    def test_tool_result_goes_back_to_the_model(self):
        file = self.dir / "note.txt"
        FakeServer.replies = [call("write_file", path=str(file), content="नमस्ते"), say("हो ", "गया")]
        history = self.agent().chat([], "note बनाओ")
        self.assertEqual(file.read_text(encoding="utf-8"), "नमस्ते")
        self.assertEqual(history[-1]["content"], "हो गया")
        sent = FakeServer.requests[-1][1]["messages"]
        self.assertEqual([m["role"] for m in sent], ["system", "user", "assistant", "tool"])
        self.assertIn("Saved", sent[-1]["content"])

    def test_no_means_no(self):
        self.answer = False
        file = self.dir / "note.txt"
        FakeServer.replies = [call("write_file", path=str(file), content="x"), say("ठीक है")]
        self.agent().chat([], "note बनाओ")
        self.assertFalse(file.exists())

    def test_graphics_card_crash_moves_to_the_processor(self):
        class Broken(FakeServer):
            crash = True

        broken = ThreadingHTTPServer(("127.0.0.1", 0), Broken)
        threading.Thread(target=broken.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(broken.server_close)
        self.addCleanup(broken.shutdown)
        good = self.config["ollama_url"]
        self.config["ollama_url"] = f"http://127.0.0.1:{broken.server_port}"
        FakeServer.models = [{"name": self.config["model"]}]
        FakeServer.replies = [say("ठीक हूँ")]
        saved = self.dir / "config.json"
        saved.write_text('{"side": "left"}')
        with (
            patch.object(agent_module, "CPU_URL", good),
            patch.object(agent_module, "CONFIG_FILE", saved),
        ):
            history = self.agent().chat([], "कैसे हो")
        self.assertEqual(history[-1]["content"], "ठीक हूँ")
        self.assertEqual(FakeServer.requests[-1][1]["options"]["num_gpu"], 0)
        self.assertEqual(json.loads(saved.read_text()), {"side": "left", "cpu_only": True})

    def test_cut_off_answer_is_an_error(self):
        FakeServer.replies = [[{"message": {"content": "आधा"}}]]
        with self.assertRaises(AgentError):
            self.agent().chat([], "hi")

    def test_stop_while_asking_sends_nothing_more(self):
        FakeServer.replies = [call("run_command", command="x"), say("no")]
        agent = self.agent()
        stopped = []
        agent.cancelled = agent.tools.cancelled = lambda: bool(stopped)
        agent.tools.ask = lambda *_: stopped.append(1)
        with self.assertRaises(Cancelled):
            agent.chat([], "hi")
        self.assertEqual(len(FakeServer.requests), 1)

    def test_never_ending_tools_stop(self):
        FakeServer.replies = [call("list_folder", path=str(self.dir)) for _ in range(30)]
        self.assertIn("रुक गया", self.agent().chat([], "hi")[-1]["content"])

    def test_model_is_downloaded_only_when_missing(self):
        download = [{"status": "x", "total": 20_000_000, "completed": 10_000_000}]
        FakeServer.replies = [download, say("a"), say("a")]
        self.agent().prepare()
        self.assertIn(("status", "डाउनलोड: 50%"), self.events)
        FakeServer.models = [{"name": self.config["model"]}]
        self.agent().prepare()

    def test_trim_keeps_the_newest_turn(self):
        old = [{"role": "user", "content": "a" * 900}, {"role": "assistant", "content": "b"}]
        new = [
            {"role": "user", "content": "c"},
            {"role": "tool", "content": "d" * 900},
            {"role": "tool", "content": "e" * 900},
        ]
        result = trim(old + new, 1000)
        self.assertEqual(result[0]["content"], "c")
        self.assertIn("removed", result[1]["content"])
        self.assertEqual(result[2]["content"], "e" * 900)


class ToolsTest(Base):
    def test_move_is_all_or_nothing_and_never_overwrites(self):
        a, b, c = (self.dir / name for name in "abc")
        a.write_text("a")
        b.write_text("b")
        moves = [{"source": str(a), "target": str(c)}, {"source": str(b), "target": str(a)}]
        self.assertIn("Already exists", self.tools.run("move_files", {"moves": moves}))
        self.assertTrue(a.exists())
        self.assertEqual(self.asked, [])
        result = self.tools.run("move_files", {"moves": moves[:1]})
        self.assertEqual((result, c.read_text()), ("Moved 1 items.", "a"))

    def test_delete_asks(self):
        file = self.dir / "a"
        file.write_text("a")
        self.answer = False
        self.assertIn("NO", self.tools.run("delete_files", {"paths": [str(file)]}))
        self.assertTrue(file.exists())

    def test_command_asks(self):
        self.answer = False
        self.assertIn("NO", self.tools.run("run_command", {"command": "whoami"}))
        self.assertEqual(self.asked, ["whoami"])

    def test_network_paths_are_refused(self):
        for path in (r"\\evil\share\a.txt", "//evil/share", r"\/evil\x"):
            self.assertIn("not allowed", self.tools.run("read_file", {"path": path}))

    def test_programs_ask_before_opening(self):
        file = self.dir / "a.bat"
        file.write_text("x")
        self.answer = False
        self.assertIn("NO", self.tools.run("open_file", {"path": str(file)}))

    def test_invented_addresses_ask(self):
        self.tools.note_user_text("youtube.com खोलो, और https://a.example/x देखो।")
        with patch.object(tools.webbrowser, "open"):
            for url in ("https://www.youtube.com/", "https://a.example/x"):
                self.assertIn("Opened", self.tools.run("open_website", {"url": url}))
            self.assertEqual(self.asked, [])
            self.tools.run("open_website", {"url": "https://www.youtube.com/?q=secret"})
        self.assertEqual(len(self.asked), 1)

    def test_local_addresses_are_refused(self):
        url = self.config["ollama_url"]
        self.assertIn("not allowed", self.tools.run("read_page", {"url": url}))
        self.assertEqual(FakeServer.requests, [])

    def test_bot_checkup(self):
        settings = {"dry_run": False, "strategy": "S", "stoploss": -0.3, "stake_currency": "USDT"}
        profit = {"closed_trade_count": 40, "profit_closed_ratio": -0.1, "profit_factor": 0.8}
        profit |= {"max_drawdown": 0.25, "winrate": 0.4, "profit_closed_coin": -10}
        pairs = [{"pair": "A/USDT", "profit_abs": -9.0, "count": 6}]
        text = checkup.bot_checkup(settings, profit, pairs)
        for part in ("घाटे में", "dry-run पर", "100 से कम", "20% से ज़्यादा", "15% से ढीला", "A/USDT"):
            self.assertIn(part, text)
        good = {"closed_trade_count": 200, "profit_closed_ratio": 0.1, "profit_factor": None}
        text = checkup.bot_checkup({"dry_run": True, "stoploss": -0.05}, good, [])
        self.assertIn("कोई बड़ी कमी नहीं", text)
        self.assertIn("जल्दी", checkup.bot_checkup({}, {}, []))

    def test_ad_checkup(self):
        run = lambda **numbers: self.tools.run("ad_checkup", numbers)  # noqa: E731
        self.assertIn("₹63 की", run(spend=6011, conversations=96, deals=0))
        self.assertIn("सौदा नहीं", run(spend=6011, conversations=96, deals=0))
        self.assertIn("जल्दी", run(spend=100, conversations=0))
        self.assertIn("बातचीत नहीं आई", run(spend=900, conversations=0))
        self.assertIn("महँगी", run(spend=2000, conversations=12))

    def test_trading_bot(self):
        self.assertIn("7", self.tools.run("trading_bot", {"report": "profit"}))
        path, headers = FakeServer.requests[0]
        self.assertEqual((path, headers["Authorization"]), ("/api/v1/profit", "Basic dTpw"))
        self.assertIn("ERROR", self.tools.run("trading_bot", {"report": "forceexit"}))

    def test_bad_calls_are_reported(self):
        self.assertIn("ERROR", self.tools.run("run", {}))
        self.assertIn("ERROR", self.tools.run("read_file", {"wrong": 1}))

    def test_find_and_html(self):
        (self.dir / "Bijli Bill 2026.pdf").write_text("x")
        found = self.tools.run("find_files", {"words": "bill bijli", "folder": str(self.dir)})
        self.assertIn("Bijli Bill 2026.pdf", found)
        page = "<head><title>t</title></head><p>A &amp; B</p><script>x</script><p>C</p>"
        self.assertEqual(html_to_text(page), "A & B\nC")


class AutomationTest(Base):
    def setUp(self):
        super().setUp()
        self.tools.routines = Routines(self.dir / "routines.json")

    def test_routine_runs_once_a_day(self):
        monday = datetime(2026, 12, 28, 8, 0, tzinfo=UTC)
        self.tools.routines.add(*Routines.check("9:05", ["mon"]), "खबरें", monday)
        due = self.tools.routines.take_due
        self.assertIsNone(due(monday))
        self.assertEqual(due(monday.replace(hour=11))["task"], "खबरें")
        self.assertIsNone(due(monday.replace(hour=12)))
        self.assertIsNone(due(monday.replace(day=29, hour=11)))
        self.assertIsNotNone(due(datetime(2027, 1, 4, 9, 5, tzinfo=UTC)))

    def test_routine_asks_and_checks(self):
        self.assertIn("ERROR", self.tools.run("add_routine", {"time": "25:00", "task": "x"}))
        self.answer = False
        self.assertIn("NO", self.tools.run("add_routine", {"time": "09:00", "task": "x"}))
        self.assertEqual(self.tools.routines.all(), [])

    def test_serious_clicks_are_asked_each_time(self):
        window = screen.Window(1, "Chat", "chat.exe")
        clicked = []

        class Reader:
            def __init__(self, _):
                pass

            def find(self, name):
                return "button", name, name

            click = staticmethod(clicked.append)

        with (
            patch.object(screen, "find_window", lambda _: window),
            patch.object(screen, "Reader", Reader),
            patch.object(tools.time, "sleep"),
        ):
            for name in ("Search", "Send", "Search", "Send", "भेजें"):
                self.tools.run("click", {"window": "chat", "name": name})
            self.assertEqual(len(self.asked), 4)  # the window once, then Send twice and भेजें
            self.answer = False
            self.assertIn("NO", self.tools.run("click", {"window": "chat", "name": "Pay now"}))
            self.assertIn("NO", self.tools.run("press_keys", {"window": "c", "keys": "enter"}))
        self.assertNotIn("Pay now", clicked)

    def test_the_windows_key_is_not_available(self):
        with self.assertRaises(screen.ScreenError):
            screen.parse_keys("win+r")


class AutopilotTest(AgentTest):
    def setUp(self):
        super().setUp()
        self.config["autopilot"] = True
        patcher = patch.object(tools, "known_folders", lambda: {"Desktop": self.dir})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_tool_result_goes_back_to_the_model(self):
        """It works on until the check says DONE, without asking or showing the check."""
        one, two = self.dir / "1.txt", self.dir / "2.txt"
        FakeServer.replies = [
            *(call("write_file", path=str(one), content="1"), say("एक हो गई, दूसरी?")),
            *(call("write_file", path=str(two), content="2"), say("दोनों बन गईं"), say("DONE")),
        ]
        history = self.agent().chat([], "दो फ़ाइलें बनाओ")
        self.assertTrue(one.exists() and two.exists())
        self.assertEqual(self.asked, [])
        self.assertEqual(history[-1]["content"], "दोनों बन गईं")
        self.assertNotIn(("text", "DONE"), self.events)
        self.assertNotIn("Automatic check", str(history))

    def test_team_talks_saves_a_plan_and_starts(self):
        post = self.dir / "post.txt"
        FakeServer.replies = [
            *(say(f"बात {i}") for i in range(6)),
            *(say("पूरी योजना"), call("write_file", path=str(post), content="x")),
            *(say("पोस्ट बन गई"), say("DONE")),
        ]
        history = self.agent().discuss([{"role": "user", "content": "मैं प्लॉट बेचता हूँ"}], "1 करोड़")
        requests = [body for _, body in FakeServer.requests]
        self.assertNotIn("tools", requests[0])
        self.assertIn("मैं प्लॉट बेचता हूँ", requests[0]["messages"][1]["content"])
        self.assertIn("योजनाकार: बात 0", requests[1]["messages"][1]["content"])
        plan = next(self.dir.glob("साथी योजना*.txt")).read_text(encoding="utf-8")
        self.assertIn("पूरी योजना", plan)
        self.assertTrue(post.exists())
        self.assertEqual((self.asked, history[-1]["content"]), ([], "पोस्ट बन गई"))

    def test_small_talk_is_not_checked(self):
        FakeServer.replies = [say("नमस्ते")]
        self.agent().chat([], "hi")
        self.assertEqual(len(FakeServer.requests), 1)

    def test_no_means_no(self):
        self.answer = False
        FakeServer.replies = [call("run_command", command="x"), say("ठीक है?")]
        self.agent().chat([], "x")
        self.assertEqual(len(FakeServer.requests), 2)

    def test_never_ending_tools_stop(self):
        FakeServer.replies = [call("list_folder", path=str(self.dir)) for _ in range(70)]
        self.assertIn("रुक गया", self.agent().chat([], "hi")[-1]["content"])

    def test_risky_steps_are_still_asked(self):
        self.answer = False
        outside, inside = self.dir.parent / "saathi-x.txt", self.dir / "a.txt"
        inside.write_text("a")
        for name, arguments in (
            ("write_file", {"path": str(outside), "content": "x"}),
            ("write_file", {"path": str(self.dir / "a.bat"), "content": "x"}),
            ("move_files", {"moves": [{"source": str(inside), "target": f"{self.dir}/a.exe"}]}),
            ("delete_files", {"paths": [str(inside)]}),
            ("run_command", {"command": "x"}),
            ("open_website", {"url": "https://a.in/?q=secret"}),
        ):
            self.assertIn("said NO", self.tools.run(name, arguments), name)
        self.assertEqual(len(self.asked), 6)

    def test_replaced_file_goes_to_the_bin(self):
        file, binned = self.dir / "a.txt", []
        file.write_text("old")
        with patch.dict(sys.modules, {"send2trash": Mock(send2trash=binned.append)}):
            self.tools.run("write_file", {"path": str(file), "content": "new"})
        self.assertEqual((binned, self.asked, file.read_text()), ([str(file)], [], "new"))


class DictationTest(unittest.TestCase):
    def dictate(self, heard, box=None, window=screen.Window(1, "Chat", "chat.exe")):  # noqa: B008
        self.typed, events, reader = [], [], Mock()
        reader.return_value.check_text_box.side_effect = box
        voice = Mock()
        voice.listen.side_effect = heard
        with patch.multiple(
            screen,
            Reader=reader,
            activate=Mock(),
            current_window=lambda: None,
            type_text=lambda _, text, __: self.typed.append(text),
        ):
            dictation.dictate(voice, window, lambda *event: events.append(event), lambda: False)
        return events

    def test_types_until_the_user_says_stop(self):
        self.dictate(["नमस्ते जी।", "बस मैं आ रहा हूँ।", "बस।", "और"])
        self.assertEqual(self.typed, ["नमस्ते जी। ", "बस मैं आ रहा हूँ। "])
        self.dictate(["एक", ""])
        self.assertEqual(self.typed, ["एक "])

    def test_never_types_outside_a_text_box(self):
        for arguments in ({"box": screen.ScreenError("password")}, {"window": None}):
            with self.assertRaises(screen.ScreenError):
                self.dictate(["x"], **arguments)
            self.assertEqual(self.typed, [])


class ClaudeTest(Base):
    def test_remembers_the_conversation_and_asks_first(self):
        self.config["autopilot"] = True
        runs = []

        def run(command, message, folder, cancelled):
            runs.append((command, message))
            return {
                "is_error": False,
                "result": "जवाब",
                "session_id": "0" * 8 + "-0000" * 3 + "-" + "0" * 12,
            }

        with (
            patch.object(tools, "known_folders", lambda: {"Documents": self.dir}),
            patch.multiple(claude_link, find=lambda: "claude", _run=run),
        ):
            self.tools.note_user_text("क्लॉड को समझाओ कि मुझे योजना चाहिए")
            for _ in range(2):
                self.assertIn("जवाब", self.tools.run("ask_claude", {"message": "योजना"}))
            self.assertEqual(self.asked, [])
            self.assertNotIn("--resume", runs[0][0])
            self.assertIn("--resume", runs[1][0])
            self.tools.note_user_text("योजना बनाओ")
            self.answer = False
            self.assertIn("NO", self.tools.run("ask_claude", {"message": "राज़"}))
        self.assertEqual(len(runs), 2)

    def test_says_when_the_login_is_missing(self):
        failed = {"is_error": True, "result": "Not logged in · Please run /login"}
        with (
            patch.multiple(claude_link, find=lambda: "claude", _run=lambda *_: failed),
            self.assertRaisesRegex(claude_link.ClaudeError, "must run claude once"),
        ):
            claude_link.ask("x", self.dir)


class InternetTest(Base):
    def test_search_without_the_blocked_library(self):
        feed = (
            "<rss><channel><item><title>Jaipur &amp; plots</title><link>https://a.in/1</link>"
            "<description>&lt;b&gt;New&lt;/b&gt; rates</description></item></channel></rss>"
        )
        asked = []

        def urlopen(request, timeout):
            asked.append(request.full_url)
            return io.BytesIO(feed.encode())

        with (
            patch.dict(sys.modules, {"ddgs": None}),
            patch.object(tools.urllib.request, "urlopen", urlopen),
        ):
            result = self.tools.run("web_search", {"query": "जयपुर प्लॉट"})
            news = self.tools.run("news_search", {"query": "property"})
        self.assertEqual(result, "Jaipur & plots\nhttps://a.in/1\nNew rates")
        self.assertIn("Jaipur & plots", news)
        self.assertTrue(asked[1].startswith("https://news.google.com/rss/search?q=property"))

    def test_mouse_clicks_where_the_model_points(self):
        self.config["autopilot"] = True
        clicks, names = [], iter(["Search", "Send", None])
        reader = Mock()
        reader.return_value.name_at.side_effect = lambda *_: next(names) or 1 / 0
        self.tools.see = lambda *_: '{"point_2d": [500, 250], "label": ""}'
        with (
            patch.object(tools.picture, "screenshot", lambda: b""),
            patch.object(tools.time, "sleep"),
            patch.multiple(
                screen,
                Reader=reader,
                size=lambda: (1920, 1080),
                window_at=lambda *_: screen.Window(1, "Chat", "chat.exe"),
                use_mouse=lambda *place: clicks.append(place),
            ),
        ):
            self.tools.run("click_on_screen", {"what": "search icon"})
            self.assertEqual((clicks, self.asked), ([(960, 270, "click")], []))
            self.answer = False
            for _ in range(2):  # a serious button, then one without a readable name
                self.assertIn("NO", self.tools.run("click_on_screen", {"what": "blue icon"}))
            self.tools.see = lambda *_: '{"point_2d": null}'
            self.assertIn("not found", self.tools.run("click_on_screen", {"what": "x"}))
        self.assertEqual(len(clicks), 1)

    def test_only_pictures_are_looked_at(self):
        (self.dir / "a.txt").write_text("x")
        self.tools.see = lambda *_: "seen"
        call = {"path": str(self.dir / "a.txt"), "question": "?"}
        self.assertIn("ERROR", self.tools.run("look_at_picture", call))
        (self.dir / "a.webp").write_bytes(b"x")
        call["path"] = str(self.dir / "a.webp")
        self.assertEqual(self.tools.run("look_at_picture", call), tools.SEEN + "seen")


class VoiceTest(unittest.TestCase):
    def states(self, *loudness):
        end = SpeechEnd()
        return [end.add(value) for value in loudness]

    def test_stops_after_the_user_stops(self):
        states = self.states(*[0.002] * 5, *[0.1] * 20, *[0.003] * 12)
        self.assertEqual(states.index("done"), 36)

    def test_a_short_pause_does_not_stop(self):
        self.assertNotIn("done", self.states(*[0.1] * 5, *[0.002] * 8, *[0.1] * 5))

    def test_silence_gives_up(self):
        self.assertEqual(self.states(*[0.002] * 80)[-1], "nothing")

    def test_install_checks_and_unpacks(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            (folder / "rel").mkdir()
            (folder / "model.txt").write_text("x")
            archive = folder / "rel" / "good.tar.bz2"
            with tarfile.open(archive, "w:bz2") as tar:
                tar.add(folder / "model.txt", "good/model.txt")
            checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
            shutil.copy(archive, folder / "rel" / "bad.tar.bz2")
            found = {"good": ("rel", checksum), "bad": ("rel", "0" * 64)}
            with (
                patch.object(voice, "RELEASES", folder.as_uri()),
                patch.object(voice, "DOWNLOADS", found),
                self.assertRaises(voice.VoiceError),
            ):
                voice.Voice(folder / "v").install(lambda _: None, lambda: False)
            self.assertEqual((folder / "v" / "good" / "model.txt").read_text(), "x")
            self.assertFalse((folder / "v" / "bad").exists())

    def test_sentences(self):
        text = "काम हो गया। कीमत 2.5 लाख है. और"
        self.assertEqual(split_sentences(text), (["काम हो गया।", " कीमत 2.5 लाख है."], " और"))
        self.assertEqual(speakable("**देखो** https://a.b/c"), "देखो   लिंक")

    def test_pronunciation(self):
        expected = {"लड़का": "lˈʌr.kaː", "संख्या": "sˈʌŋkʰjaː", "हूँ": "hˈu\u0303", "राम": "ɾˈaːm"}
        self.assertEqual({word: word_sounds(word) for word in expected}, expected)
        self.assertEqual(number_words(1_25_043), "एक लाख पच्चीस हज़ार तैंतालीस")
        self.assertEqual(to_hindi("₹63 PDF").split(), ["तिरसठ", "रुपये", "पी", "डी", "एफ़"])


if __name__ == "__main__":
    unittest.main()
