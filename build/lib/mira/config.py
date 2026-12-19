"""Settings: secrets come only from environment variables; choices come from mira.settings.json."""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(RuntimeError):
    """A required setting is missing or invalid."""


SOURCES = ("google_news", "arxiv", "gdelt", "openalex", "crossref", "youtube")
PLATFORMS = ("instagram", "youtube")

DEFAULT_PROFILE: dict[str, Any] = {
    "niche": "AI and technology",
    "region": "IN",
    "language": "en",
    "timezone": "Asia/Kolkata",
    "topics_per_day": 5,
    "script_format": "SHORT",            # SHORT (reel) or DOCUMENTARY (long YouTube video)
    "script_language": "EN",             # EN or HI
    "reel_seconds": 45,
    "youtube_seconds": 480,
    "script_style": "friendly, clear and simple",
    "script_guide": "",                  # empty: Mira's own guide (mira/guides/script_guide.md); or a path to yours
    "default_hashtags": [],
    "youtube_privacy": "private",
    "platforms": ["instagram"],          # add "youtube" once the channel and its secrets exist
    "accounts": {"instagram": "personal AI account", "youtube": "main channel"},
    "publish_mode": "api",               # api: Mira posts after your yes; manual: Mira gives you a folder to upload
    "sources": list(SOURCES),
    "approval_hours": {"G1": 72, "G5": 24},
    # Free-tier call limits per day. The money ceiling is always 0: Mira never spends.
    "daily_limits": {"gemini": 50, "google_news": 20, "arxiv": 10, "gdelt": 10, "openalex": 10, "crossref": 10,
                     "youtube": 20},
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


def _positive_int(profile: dict[str, Any], key: str) -> None:
    value = profile[key]
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ConfigError(f"{key} must be a positive whole number.")


def load_profile(path: Path) -> dict[str, Any]:
    profile = copy.deepcopy(DEFAULT_PROFILE)
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{path.name} is not valid JSON: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ConfigError(f"{path.name} must hold one JSON object.")
        for key, value in loaded.items():          # nested dicts merge, so you only list what you change
            if isinstance(value, dict) and isinstance(profile.get(key), dict):
                profile[key] = {**profile[key], **value}
            else:
                profile[key] = value

    region = str(profile["region"]).upper()
    if len(region) != 2 or not region.isalpha():
        raise ConfigError("region must be a 2-letter country code, like IN.")
    profile["region"] = region
    if profile["language"] not in ("en", "hi"):
        raise ConfigError("language must be 'en' or 'hi'.")
    profile["script_format"] = str(profile["script_format"]).upper()
    if profile["script_format"] not in ("SHORT", "DOCUMENTARY"):
        raise ConfigError("script_format must be SHORT or DOCUMENTARY.")
    profile["script_language"] = str(profile["script_language"]).upper()
    if profile["script_language"] not in ("EN", "HI"):
        raise ConfigError("script_language must be EN or HI.")
    if profile["youtube_privacy"] not in ("private", "unlisted", "public"):
        raise ConfigError("youtube_privacy must be private, unlisted or public.")
    if profile["publish_mode"] not in ("api", "manual"):
        raise ConfigError("publish_mode must be 'api' or 'manual'.")
    profile["platforms"] = [str(p).lower() for p in profile["platforms"]]
    bad = set(profile["platforms"]) - set(PLATFORMS)
    if bad:
        raise ConfigError(f"Unknown platforms: {sorted(bad)}. Mira supports instagram and youtube.")
    if not profile["platforms"]:
        raise ConfigError("platforms needs at least one platform, like [\"instagram\"].")
    bad = set(profile["sources"]) - set(SOURCES)
    if bad:
        raise ConfigError(f"Unknown sources: {sorted(bad)}. Choose from {', '.join(SOURCES)}.")
    guide = profile["script_guide"]
    if not isinstance(guide, str):
        raise ConfigError("script_guide must be a file path in quotes, or \"\" for Mira's own guide.")
    if guide.strip():                          # a relative path is read from the folder of the settings file
        guide_path = Path(guide.strip()).expanduser()
        if not guide_path.is_absolute():
            guide_path = path.parent / guide_path
        if not guide_path.is_file():
            raise ConfigError(f"script_guide points to {guide_path}, which doesn't exist.")
        profile["script_guide"] = str(guide_path.resolve())
    if not isinstance(profile["default_hashtags"], list):
        raise ConfigError("default_hashtags must be a list, like [\"AI\", \"tech\"].")
    for key in ("reel_seconds", "youtube_seconds", "topics_per_day"):
        _positive_int(profile, key)
    for gate, hours in profile["approval_hours"].items():
        if gate not in ("G1", "G5") or not isinstance(hours, (int, float)) or hours <= 0:
            raise ConfigError("approval_hours takes G1 and G5 with a positive number of hours.")
    for name, limit in profile["daily_limits"].items():
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
            raise ConfigError(f"daily_limits.{name} must be a whole number of calls (0 or more).")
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
