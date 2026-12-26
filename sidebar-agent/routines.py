"""Tasks that Saathi does by itself at a set time, while it is open."""

import json
import re
from datetime import datetime
from pathlib import Path


DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


class Routines:
    def __init__(self, file: Path):
        self.file = file

    def all(self) -> list[dict]:
        return json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else []

    def _save(self, routines: list[dict]) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(routines, ensure_ascii=False, indent=2)
        self.file.write_text(text, encoding="utf-8")

    @staticmethod
    def check(time: str, days: list[str]) -> tuple[str, list[str]]:
        match = re.fullmatch(r"(\d{1,2}):(\d{2})", time.strip())
        if not match or int(match[1]) > 23 or int(match[2]) > 59:
            raise ValueError("time must be 24-hour HH:MM, for example 09:30")
        chosen = [day.lower()[:3] for day in days] or DAYS
        if not set(chosen) <= set(DAYS):
            raise ValueError(f"days must be from {DAYS}")
        return f"{int(match[1]):02}:{match[2]}", [day for day in DAYS if day in chosen]

    def add(self, time: str, days: list[str], task: str, now: datetime) -> None:
        # If today's time has passed already, it starts tomorrow.
        done = f"{now:%Y-%m-%d}" if f"{now:%H:%M}" >= time else ""
        routines = self.all()
        number = max((routine["number"] for routine in routines), default=0) + 1
        routines.append(
            {"number": number, "time": time, "days": days, "task": task, "last_done": done}
        )
        self._save(routines)

    def remove(self, number: int) -> bool:
        routines = self.all()
        kept = [routine for routine in routines if routine["number"] != number]
        self._save(kept)
        return len(kept) < len(routines)

    def take_due(self, now: datetime) -> dict | None:
        """The next task that is due today, marked as done so that it runs once."""
        routines, today = self.all(), f"{now:%Y-%m-%d}"
        for routine in sorted(routines, key=lambda item: item["time"]):
            due = DAYS[now.weekday()] in routine["days"] and routine["time"] <= f"{now:%H:%M}"
            if due and routine["last_done"] != today:
                routine["last_done"] = today
                self._save(routines)
                return routine
        return None
