"""Hands work to Claude Code on this computer, with the user's own Claude login."""

import json
import re
import shutil
import subprocess
import time
from pathlib import Path


TIME_LIMIT = 15 * 60
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ONLINE = "WebSearch,WebFetch"
TOOLS = f"Read,Write,Edit,Glob,Grep,{ONLINE}"  # no commands
INTRODUCTION = """# About this folder

The messages here come from साथी (Saathi), a small local agent in a sidebar. It passes on what \
its user explained by voice or text, so expect hearing mistakes.

- The user is not a programmer. Answer in simple Hindi (Devanagari), result first, short: \
साथी reads the answer aloud.
- Do the work instead of explaining it. Save longer results as files in this folder and name them.
- Note lasting facts about the user's work in notes.md here, and read it when it helps. No \
passwords.
- साथी can open apps, click, type and use files on this computer. If a step needs that, end with \
a line "साथी के लिए: ..." with one clear instruction.
- Never promise income. Sending, paying and publishing are decided by the user alone.
"""


class ClaudeError(Exception):
    pass


def find() -> str | None:
    installed = Path.home() / ".local" / "bin" / "claude.exe"
    return shutil.which("claude") or (str(installed) if installed.exists() else None)


def _run(command: list[str], message: str, folder: Path, cancelled) -> dict:
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=folder,
        creationflags=NO_WINDOW,
    )
    deadline, data = time.monotonic() + TIME_LIMIT, message.encode()
    while True:
        try:
            output, errors = process.communicate(data, timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            data = None
            if cancelled() or time.monotonic() > deadline:
                process.kill()
                process.communicate()
                raise ClaudeError("Claude was stopped before it finished.") from None
    try:
        return json.loads(output)
    except ValueError:
        text = (errors or output).decode(errors="replace").strip()
        return {"is_error": True, "result": text[-500:]}


def ask(message: str, folder: Path, cancelled=lambda: False) -> str:
    program = find()
    if not program:
        raise ClaudeError("Claude Code is not installed on this computer yet.")
    folder.mkdir(parents=True, exist_ok=True)
    if not (folder / "CLAUDE.md").exists():
        (folder / "CLAUDE.md").write_text(INTRODUCTION, encoding="utf-8")
    command = [program, "-p", "--output-format", "json", "--permission-mode", "acceptEdits"]
    command += ["--tools", TOOLS, "--allowedTools", ONLINE]
    session = folder / ".session"
    known = session.read_text().strip() if session.exists() else ""
    answer = {"is_error": True}
    if re.fullmatch(r"[0-9a-f-]{36}", known):
        answer = _run([*command, "--resume", known], message, folder, cancelled)
        if answer.get("is_error") and "No conversation found" not in str(answer):
            raise ClaudeError(_reason(answer))
    if answer.get("is_error"):
        answer = _run(command, message, folder, cancelled)
    if answer.get("is_error"):
        raise ClaudeError(_reason(answer))
    if answer.get("session_id"):
        session.write_text(answer["session_id"])
    return answer.get("result") or "Claude finished without a text."


def _reason(answer: dict) -> str:
    text = str(answer.get("result") or answer.get("errors") or answer.get("subtype"))
    if re.search(r"log ?in|api key|authenticat", text, re.IGNORECASE):
        return f"Claude Code is not logged in. The user must run claude once and log in. ({text})"
    return f"Claude: {text}"
