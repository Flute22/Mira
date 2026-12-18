"""Settings: secrets come only from environment variables; choices come from mira.settings.json."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(RuntimeError):
    """A required setting is missing or invalid."""


DEFAULT_PROFILE: dict[str, Any] = {
    "niche": "AI and technology",
    "region": "IN",
    "language": "en",
    "topics_per_day": 5,
    "reel_seconds": 45,
    "youtube_seconds": 480,
    "script_style": "friendly, clear and simple",
    "default_hashtags": [],
    "youtube_privacy": "private",
    "platforms": ["instagram", "youtube"],
    "daily_limits": {"gemini": 50},
}


def _load_dotenv(path: Path) -> None:
    """Load KEY=VALUE lines from a local .env file without overriding real env vars."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def load_profile(path: Path) -> dict[str, Any]:
    profile = dict(DEFAULT_PROFILE)
    if path.is_file():
        try:
            profile.update(json.loads(path.read_text(encoding="utf-8")))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{path.name} is not valid JSON: {exc}") from exc

    region = str(profile["region"]).upper()
    if len(region) != 2 or not region.isalpha():
        raise ConfigError("region must be a 2-letter country code, like IN.")
    profile["region"] = region
    if profile["language"] not in ("en", "hi"):
        raise ConfigError("language must be 'en' or 'hi'.")
    if profile["youtube_privacy"] not in ("private", "unlisted", "public"):
        raise ConfigError("youtube_privacy must be private, unlisted or public.")
    bad = set(profile["platforms"]) - {"instagram", "youtube"}
    if bad:
        raise ConfigError(f"Unknown platforms: {sorted(bad)}")
    for key in ("reel_seconds", "youtube_seconds", "topics_per_day"):
        if not isinstance(profile[key], int) or profile[key] <= 0:
            raise ConfigError(f"{key} must be a positive whole number.")
    return profile


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str | None
    gemini_model: str
    youtube_api_key: str | None
    data_dir: Path
    output_dir: Path
    profile: dict[str, Any] = field(default_factory=dict)

    @property
    def niche(self) -> str: return self.profile["niche"]
    @property
    def region(self) -> str: return self.profile["region"]
    @property
    def language(self) -> str: return self.profile["language"]

    def require_gemini(self) -> str:
        if not self.gemini_api_key:
            raise ConfigError("GEMINI_API_KEY is not set. Add it to .env locally or to GitHub Secrets.")
        return self.gemini_api_key


def load_settings(root: Path | None = None) -> Settings:
    root = (root or Path.cwd()).resolve()
    _load_dotenv(root / ".env")

    def opt(name: str) -> str | None:
        value = os.environ.get(name, "").strip()
        return value or None

    data_dir = Path(opt("MIRA_DATA_DIR") or root / "data")
    output_dir = Path(opt("MIRA_OUTPUT_DIR") or root / "output")
    data_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    return Settings(
        gemini_api_key=opt("GEMINI_API_KEY"),
        gemini_model=opt("MIRA_GEMINI_MODEL") or "gemini-2.5-flash-lite",
        youtube_api_key=opt("YOUTUBE_API_KEY"),
        data_dir=data_dir,
        output_dir=output_dir,
        profile=load_profile(root / "mira.settings.json"),
    )
