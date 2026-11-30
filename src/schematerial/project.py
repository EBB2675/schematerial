"""A mapping project: a folder that holds the crosswalks.

    <folder>/mappings/bam-v0_to_bam-v1.sssom.tsv
    <folder>/mappings/bam-v1_to_pmdco.sssom.tsv
    <folder>/mappings/bam-v0_to_pmdco.sssom.tsv
    <folder>/.schematerial/chats/...        assistant conversations (not shared)

Personal settings (who reviews, which model) live in ~/.config/schematerial.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from schematerial.agent.chatgpt import config_home, write_private
from schematerial.crosswalk import DEFAULT_LICENSE, Crosswalk, Reviewer
from schematerial.matching import Matcher
from schematerial.sources import PAIRS, schema

SETTINGS = {
    "reviewer_id": "",
    "reviewer_label": "",
    "license": DEFAULT_LICENSE,
    "provider": "chatgpt",
    "model": "",
}


class Settings:
    def __init__(self, home: Path | None = None):
        self.path = (home or config_home()) / "settings.json"
        self._lock = threading.Lock()

    def read(self) -> dict[str, Any]:
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            stored = {}
        return {key: stored.get(key, default) for key, default in SETTINGS.items()}

    def update(self, changes: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            current = self.read()
            for key, value in changes.items():
                if key in SETTINGS:
                    current[key] = str(value or "").strip()
            write_private(self.path, current)
            return current

    def reviewer(self) -> Reviewer:
        values = self.read()
        return Reviewer(values["reviewer_id"], values["reviewer_label"])


class Project:
    def __init__(self, folder: Path, settings: Settings | None = None):
        self.folder = folder.resolve()
        self.settings = settings or Settings()
        self._crosswalks: dict[str, Crosswalk] = {}
        self._matchers: dict[str, Matcher] = {}
        self._lock = threading.Lock()

    @property
    def workdir(self) -> Path:
        return self.folder / ".schematerial"

    def crosswalk(self, pair_key: str) -> Crosswalk:
        pair = PAIRS[pair_key]
        with self._lock:
            if pair_key not in self._crosswalks:
                self._crosswalks[pair_key] = Crosswalk(
                    self.folder / "mappings" / pair.filename,
                    pair,
                    schema(pair.source).version,
                    schema(pair.target).version,
                    license=self.settings.read()["license"],
                )
                self._ignore_workdir()
            crosswalk = self._crosswalks[pair_key]
            if not crosswalk.path.exists():
                # Browsing can cache an empty crosswalk before its first saved decision.
                crosswalk.license = self.settings.read()["license"]
            return crosswalk

    def matcher(self, pair_key: str) -> Matcher:
        with self._lock:
            if pair_key not in self._matchers:
                self._matchers[pair_key] = Matcher(PAIRS[pair_key])
            return self._matchers[pair_key]

    def changed(self, pair_key: str) -> None:
        """The crosswalk changed: cached matcher results may be stale."""
        self.matcher(pair_key).forget()

    def _ignore_workdir(self) -> None:
        ignore = self.workdir / ".gitignore"
        if not ignore.exists():
            self.workdir.mkdir(parents=True, exist_ok=True)
            ignore.write_text("*\n", encoding="utf-8")
