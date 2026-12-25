"""Tools the agent may use on the computer.

Anything that changes, deletes, runs or could leak data goes through ``ask`` first.
"""

import base64
import html
import ipaddress
import json
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request
import webbrowser
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree


MAX_OUTPUT = 4000
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SKIP_DIRS = {"appdata", "node_modules", ".git", ".venv", "venv", "__pycache__", "$recycle.bin"}
# Files that open in a viewer. Everything else could execute code, so it needs a yes.
SAFE_TO_OPEN = {
    *(".txt", ".md", ".csv", ".json", ".log", ".pdf", ".docx", ".xlsx", ".pptx"),
    *(".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"),
    *(".mp3", ".wav", ".m4a", ".mp4", ".mkv", ".avi", ".mov"),
}
BOT_REPORTS = {
    "status": "status",
    "profit": "profit",
    "balance": "balance",
    "count": "count",
    "daily": "daily?timescale=7",
    "performance": "performance",
    "stats": "stats",
    "recent_trades": "trades?limit=20",
    "whitelist": "whitelist",
    "locks": "locks",
    "logs": "logs?limit=30",
}

DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ToolError(Exception):
    """A problem that is reported back to the model."""


def _folder_from_registry(value: str) -> Path | None:
    """Desktop and Documents often live inside OneDrive; Windows keeps the real place here."""
    try:
        import winreg

        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            return Path(os.path.expandvars(winreg.QueryValueEx(handle, value)[0]))
    except (ImportError, OSError):
        return None


def known_folders() -> dict[str, Path]:
    home = Path.home()
    return {
        "Desktop": _folder_from_registry("Desktop") or home / "Desktop",
        "Documents": _folder_from_registry("Personal") or home / "Documents",
        "Downloads": _folder_from_registry("{374DE290-123F-4565-9164-39C4925E467B}")
        or home / "Downloads",
        "Pictures": _folder_from_registry("My Pictures") or home / "Pictures",
    }


def resolve(path: str) -> Path:
    text = os.path.expandvars(str(path).strip().strip('"'))
    # Merely touching a network path sends the Windows login hash to that server.
    if text.replace("\\", "/").startswith("//"):
        raise ToolError("Network paths are not allowed.")
    result = Path(text).expanduser()
    if not result.is_absolute():
        parts = result.parts
        folders = {name.lower(): folder for name, folder in known_folders().items()}
        if parts and parts[0].lower() in folders:
            result = folders[parts[0].lower()].joinpath(*parts[1:])
        else:
            result = Path.home() / result
    return Path(os.path.normpath(result))


def is_public_host(host: str) -> bool:
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError as error:
        raise ToolError(f"Website not found: {host}") from error
    return all(ipaddress.ip_address(address).is_global for address in found)


def check_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ToolError("Only full http:// or https:// addresses work.")
    if not is_public_host(parts.hostname):
        raise ToolError("Addresses on this computer or the local network are not allowed.")
    return url


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def html_to_text(page: str) -> str:
    page = re.sub(r"(?is)<(script|style|noscript|svg|head)\b.*?</\1\s*>|<!--.*?-->", " ", page)
    page = re.sub(r"(?i)<(br|/p|/div|/li|/tr|/h\d)\b[^>]*>", "\n", page)
    page = html.unescape(re.sub(r"<[^>]+>", " ", page))
    lines = (re.sub(r"\s+", " ", line).strip() for line in page.splitlines())
    return "\n".join(line for line in lines if line)


class Tools:
    def __init__(self, config: dict, ask, cancelled=lambda: False):
        self.config = config
        self.ask = ask
        self.cancelled = cancelled
        self.user_text = ""
        self.known_urls: set[str] = set()

    # -- plumbing ---------------------------------------------------------

    def note_user_text(self, text: str) -> None:
        self.user_text += "\n" + text.lower()
        self.known_urls.update(
            url.rstrip(".,;:!?)।") for url in re.findall(r"https?://[^\s<>\"']+", text)
        )

    def run(self, name: str, arguments: dict) -> str:
        if name not in SCHEMAS:
            return f"ERROR: there is no tool named {name}"
        try:
            result = getattr(self, name)(**arguments)
        except ToolError as error:
            return f"ERROR: {error}"
        except Exception as error:  # the model should hear about any failure
            return f"ERROR: {type(error).__name__}: {error}"
        if len(result) > MAX_OUTPUT:
            result = result[:MAX_OUTPUT] + "\n[... cut, the rest was not read]"
        return result

    def _confirm(self, title: str, details: str) -> None:
        if not self.ask(title, details) or self.cancelled():
            raise ToolError("The user said NO. Do not try this another way.")

    def _confirm_url(self, url: str) -> None:
        """An address made up by the model could carry private data out, so show it first."""
        parts = urlsplit(url)
        host = (parts.hostname or "").removeprefix("www.")
        homepage = parts.path in ("", "/") and not parts.query and not parts.fragment
        if url in self.known_urls or (homepage and host and host in self.user_text):
            return
        self._confirm("यह वेब पता खोलूँ?", url)
        self.known_urls.add(url)

    # -- files ------------------------------------------------------------

    def list_folder(self, path: str) -> str:
        folder = resolve(path)
        entries = sorted(folder.iterdir(), key=lambda item: item.name.lower())
        lines = [f"{folder} ({len(entries)} items)"]
        for item in entries:
            if item.is_dir():
                lines.append(f"[folder] {item.name}")
            else:
                lines.append(f"{item.name} ({item.lstat().st_size / 1024:.0f} KB)")
        return "\n".join(lines)

    def find_files(self, words: str, folder: str = "~") -> str:
        wanted = words.lower().split()
        root = resolve(folder)
        if not wanted or not root.is_dir():
            raise ToolError("Give some words and an existing folder.")
        found: list[str] = []
        deadline = time.monotonic() + 20
        for current, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
            for name in dirs + files:
                if all(word in name.lower() for word in wanted):
                    found.append(str(Path(current) / name))
            if len(found) >= 50 or self.cancelled():
                break
            if time.monotonic() > deadline:
                found.append("[stopped after 20 seconds; search a smaller folder]")
                break
        return "\n".join(found[:51]) or "Nothing found."

    def read_file(self, path: str) -> str:
        file = resolve(path)
        kind = file.suffix.lower()
        if kind == ".pdf":
            from pypdf import PdfReader

            text = ""
            for page in PdfReader(file).pages:
                text += (page.extract_text() or "") + "\n"
                if len(text) > MAX_OUTPUT:
                    break
            return text.strip() or "This PDF has no readable text (probably a scan)."
        if kind == ".docx":
            with zipfile.ZipFile(file) as archive:
                root = ElementTree.fromstring(archive.read("word/document.xml"))
            space = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            return "\n".join(
                "".join(t.text or "" for t in p.iter(f"{space}t")) for p in root.iter(f"{space}p")
            )
        with file.open("rb") as handle:
            data = handle.read(MAX_OUTPUT * 4)
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            return data.decode("utf-16", errors="replace")
        if b"\0" in data:
            raise ToolError("This is not a text file.")
        return data.decode("utf-8-sig", errors="replace")

    def write_file(self, path: str, content: str) -> str:
        file = resolve(path)
        exists = file.exists()
        title = "पुरानी फ़ाइल को बदल दूँ?" if exists else "यह फ़ाइल बनाऊँ?"
        self._confirm(title, f"{file}\n\n{content}")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")
        return f"Saved {file}"

    def move_files(self, moves: list[dict]) -> str:
        pairs = [(resolve(move["source"]), resolve(move["target"])) for move in moves]
        if not pairs:
            raise ToolError("No files given.")
        for source, target in pairs:
            if not source.exists():
                raise ToolError(f"Not found: {source}. Nothing was moved.")
            if target.exists():
                raise ToolError(f"Already exists: {target}. Nothing was moved.")
        if len({str(target).lower() for _, target in pairs}) != len(pairs):
            raise ToolError("Two files have the same target. Nothing was moved.")
        details = "\n\n".join(f"{source}\n  → {target}" for source, target in pairs)
        self._confirm(f"{len(pairs)} चीज़ें यहाँ से वहाँ ले जाऊँ?", details)
        import shutil

        for done, (source, target) in enumerate(pairs):
            try:
                if target.exists():
                    raise FileExistsError(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(source, target)
            except OSError as error:
                raise ToolError(f"Moved {done} of {len(pairs)}, then stopped: {error}") from error
        return f"Moved {len(pairs)} items."

    def delete_files(self, paths: list[str]) -> str:
        from send2trash import send2trash

        files = [resolve(path) for path in paths]
        missing = [str(file) for file in files if not file.exists()]
        if missing or not files:
            raise ToolError(f"Not found: {missing}. Nothing was deleted.")
        self._confirm(
            f"{len(files)} चीज़ें Recycle Bin में डालूँ?", "\n".join(str(file) for file in files)
        )
        for file in files:
            send2trash(str(file))
        return f"Moved {len(files)} items to the Recycle Bin."

    def open_file(self, path: str) -> str:
        file = resolve(path)
        if not file.exists():
            raise ToolError(f"Not found: {file}")
        if not file.is_dir() and file.suffix.lower() not in SAFE_TO_OPEN:
            self._confirm("यह फ़ाइल खोलूँ? इससे कोई प्रोग्राम चल सकता है।", str(file))
        os.startfile(file)  # type: ignore[attr-defined]
        return f"Opened {file}"

    # -- programs ---------------------------------------------------------

    def _powershell(self, command: str, timeout: int) -> str:
        process = subprocess.Popen(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                # Smart App Control may forbid this setting; the command itself still works.
                "try { [Console]::OutputEncoding=[Text.Encoding]::UTF8 } catch {}; " + command,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=Path.home(),
            creationflags=NO_WINDOW,
        )
        deadline = time.monotonic() + timeout
        while True:
            try:
                output, _ = process.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if self.cancelled() or time.monotonic() > deadline:
                    process.kill()
                    raise ToolError("The command was stopped before it finished.") from None
        text = output.decode("utf-8", errors="replace").strip()
        return text if process.returncode == 0 else f"{text}\n[exit code {process.returncode}]"

    def open_app(self, name: str) -> str:
        raw = self._powershell("ConvertTo-Json @(Get-StartApps | Select-Object Name,AppID)", 30)
        apps = {
            app["Name"]: app["AppID"]
            for app in json.loads(raw)
            if "uninstall" not in app["Name"].lower()
        }
        matches = sorted((app for app in apps if name.lower() in app.lower()), key=len)
        if not matches:
            raise ToolError(f"No such app. Installed apps: {', '.join(sorted(apps))}")
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{apps[matches[0]]}"])
        return f"Opened {matches[0]}"

    def run_command(self, command: str) -> str:
        self._confirm("यह कमांड चलाऊँ?", command)
        return self._powershell(command, 300) or "Done, no output."

    # -- internet ---------------------------------------------------------

    def web_search(self, query: str) -> str:
        from ddgs import DDGS

        results = DDGS().text(query, max_results=6)
        self.known_urls.update(result["href"] for result in results)
        return "\n\n".join(f"{r['title']}\n{r['href']}\n{r['body']}" for r in results)

    def read_page(self, url: str) -> str:
        self._confirm_url(url)
        check_url(url)
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        opener = urllib.request.build_opener(_CheckedRedirect)
        with opener.open(request, timeout=20) as response:
            data = response.read(2_000_000)
            charset = response.headers.get_content_charset() or "utf-8"
            kind = response.headers.get_content_type()
        if not (kind.startswith("text/") or "json" in kind or "xml" in kind):
            raise ToolError(f"This is not a page of text ({kind}).")
        text = data.decode(charset, errors="replace")
        return html_to_text(text) if "html" in kind else text

    def open_website(self, url: str) -> str:
        if urlsplit(url).scheme not in ("http", "https"):
            raise ToolError("Only full http:// or https:// addresses work.")
        self._confirm_url(url)
        webbrowser.open(url)
        return f"Opened {url} in the browser."

    # -- trading bot (read only) ------------------------------------------

    def trading_bot(self, report: str) -> str:
        if report not in BOT_REPORTS:
            raise ToolError(f"Choose one of: {', '.join(BOT_REPORTS)}")
        bot = self.config["freqtrade"]
        if not bot["password"]:
            raise ToolError("Freqtrade is not set up. The user must fill it in under ⚙ settings.")
        login = base64.b64encode(f"{bot['username']}:{bot['password']}".encode()).decode()
        request = urllib.request.Request(
            f"{bot['url'].rstrip('/')}/api/v1/{BOT_REPORTS[report]}",
            headers={"Authorization": f"Basic {login}"},
        )
        try:
            with DIRECT.open(request, timeout=15) as response:
                return json.dumps(json.load(response), ensure_ascii=False)
        except urllib.error.HTTPError as error:
            raise ToolError(f"Freqtrade answered {error.code}: {error.read()[:300]!r}") from error
        except urllib.error.URLError as error:
            raise ToolError(f"Freqtrade is not running or not reachable: {error}") from error


def _schema(description: str, optional: tuple = (), **properties) -> dict:
    fields = {
        key: {"type": "string", "description": value} if isinstance(value, str) else value
        for key, value in properties.items()
    }
    required = [key for key in fields if key not in optional]
    return {
        "description": description,
        "parameters": {"type": "object", "properties": fields, "required": required},
    }


SCHEMAS = {
    "list_folder": _schema("List what is in a folder.", path="Folder path"),
    "find_files": _schema(
        "Find files and folders by words in their name.",
        optional=("folder",),
        words="Words that must all be in the name",
        folder="Where to search; default is the home folder",
    ),
    "read_file": _schema("Read a text, PDF or Word (.docx) file.", path="File path"),
    "write_file": _schema(
        "Create a text file, or replace all of its content.",
        path="File path",
        content="The complete text",
    ),
    "move_files": _schema(
        "Move or rename files and folders. Send all moves together in one call.",
        moves={
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "Full path now"},
                    "target": {"type": "string", "description": "Full new path with file name"},
                },
                "required": ["source", "target"],
            },
        },
    ),
    "delete_files": _schema(
        "Put files or folders in the Recycle Bin.",
        paths={"type": "array", "items": {"type": "string"}},
    ),
    "open_file": _schema("Open a file or folder on the screen.", path="Path"),
    "open_app": _schema("Start an installed app.", name="App name in English, e.g. Notepad"),
    "run_command": _schema(
        "Run a Windows PowerShell command. Only when no other tool fits.", command="The command"
    ),
    "web_search": _schema("Search the internet.", query="Search words, without private data"),
    "read_page": _schema("Read the text of a web page.", url="Full address"),
    "open_website": _schema("Open a web page in the user's browser.", url="Full address"),
    "trading_bot": _schema(
        "Read a report from the user's Freqtrade trading bot. It cannot trade.",
        report={"type": "string", "enum": list(BOT_REPORTS)},
    ),
}
