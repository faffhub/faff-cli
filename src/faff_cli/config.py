"""
faff-cli configuration.

Read from the [faff-cli] section of the ledger's config.toml.
All settings default to True if the section is absent.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

import toml


ALL_FIELDS = ["title", "role", "subject", "impact", "mode", "trackers", "note"]


@dataclass
class SessionConfig:
    title: bool = True
    role: bool = True
    impact: bool = True
    mode: bool = True
    subject: bool = True
    trackers: bool = True
    note: bool = True
    max_trackers: int = 0  # 0 = unlimited, 1 = at most one, etc.

    def enabled_fields(self) -> List[str]:
        """Return field names in canonical order, filtered to enabled ones."""
        return [f for f in ALL_FIELDS if getattr(self, f)]


@dataclass
class CliConfig:
    session: SessionConfig = field(default_factory=SessionConfig)


def _ledger_config_path() -> Path:
    faff_dir = os.environ.get("FAFF_DIR")
    root = Path(faff_dir) if faff_dir else Path.home() / ".faff"
    return root / "config.toml"


def load_config() -> CliConfig:
    path = _ledger_config_path()
    if not path.exists():
        return CliConfig()

    try:
        data = toml.load(path)
    except Exception:
        return CliConfig()

    cli_data = data.get("faff-cli", {})
    session_data = cli_data.get("session", {})
    session = SessionConfig(
        title=session_data.get("title", True),
        role=session_data.get("role", True),
        impact=session_data.get("impact", True),
        mode=session_data.get("mode", True),
        subject=session_data.get("subject", True),
        trackers=session_data.get("trackers", True),
        note=session_data.get("note", True),
        max_trackers=session_data.get("max_trackers", 0),
    )

    return CliConfig(session=session)
