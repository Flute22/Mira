"""Agent 6: SEO & Publishing.

Builds a per-platform package (title, description, caption, hashtags) from the
approved script and your settings, then posts it only after gate G5: you
confirm each platform. If an upload outcome is unclear, it is marked
'unknown' and never retried blindly.

Credentials come only from environment variables / GitHub Secrets:
  YouTube:   YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN
  Instagram: IG_USER_ID, IG_ACCESS_TOKEN (Facebook Login for Business token), IG_GRAPH_VERSION
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from ..store import Store

log = logging.getLogger(__name__)


class PublishError(RuntimeError):
    pass


def _env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise PublishError(f"{name} is not set. Add it to .env or GitHub Secrets.")
    return value


def build_package(script: dict[str, Any], platform: str, profile: dict[str, Any]) -> dict[str, Any]:
    body = script["body"]
    tags = list(dict.fromkeys(body["hashtags"] + profile.get("default_hashtags", [])))[:10]
    sources = "\n".join(body.get("sources", []))
    if platform == "youtube":
        return {
            "title": body["youtube_title"][:100],
            "description": f"{body['youtube_description']}\n\nSources:\n{sources}\n\n"
                           + " ".join(f"#{t}" for t in tags[:5]),
            "tags": tags,
            "privacy": profile.get("youtube_privacy", "private"),
        }
    if platform == "instagram":
        return {"caption": f"{body['caption']}\n\n" + " ".join(f"#{t}" for t in tags)}
    raise ValueError("platform must be 'youtube' or 'instagram'")


def write_manual_package(video_path: Path, pkg: dict[str, Any], out_dir: Path, platform: str) -> Path:
    """Blueprint fallback: a folder you can upload by hand."""
    folder = out_dir / f"{video_path.stem}_{platform}_package"
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy2(video_path, folder / video_path.name)
    (folder / "post.json").write_text(json.dumps(pkg, indent=2, ensure_ascii=False), encoding="utf-8")
    return folder


# ---------- YouTube (official Data API v3, resumable upload) ----------

def _youtube_token() -> str:
    data = urllib.parse.urlencode({
        "client_id": _env("YOUTUBE_CLIENT_ID"),
        "client_secret": _env("YOUTUBE_CLIENT_SECRET"),
        "refresh_token": _env("YOUTUBE_REFRESH_TOKEN"),
        "grant_type": "refresh_token",
    }).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())["access_token"]
    except (urllib.error.URLError, KeyError, json.JSONDecodeError) as exc:
        raise PublishError("Could not get a YouTube access token. Check the YouTube secrets.") from exc


def upload_youtube(video: Path, pkg: dict[str, Any]) -> str:
    token = _youtube_token()
    meta = {
        "snippet": {"title": pkg["title"], "description": pkg["description"],
                    "tags": pkg["tags"], "categoryId": "28"},
        "status": {"privacyStatus": pkg["privacy"], "selfDeclaredMadeForKids": False},
    }
    size = video.stat().st_size
    start = urllib.request.Request(
        "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
        data=json.dumps(meta).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8",
                 "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)})
    with urllib.request.urlopen(start, timeout=60) as resp:
        session_url = resp.headers["Location"]
    put = urllib.request.Request(session_url, data=video.read_bytes(), method="PUT",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4"})
    with urllib.request.urlopen(put, timeout=900) as resp:
        return json.loads(resp.read())["id"]


# ---------- Instagram Reels (official Graph API, resumable upload) ----------

def _graph(method: str, url: str, token: str, data: dict[str, str] | None = None) -> dict[str, Any]:
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(url, data=body, method=method, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())


def upload_instagram(video: Path, pkg: dict[str, Any]) -> str:
    ig_id, token = _env("IG_USER_ID"), _env("IG_ACCESS_TOKEN")
    version = os.environ.get("IG_GRAPH_VERSION", "v26.0")
    base = f"https://graph.facebook.com/{version}"

    container = _graph("POST", f"{base}/{ig_id}/media", token,
                       {"media_type": "REELS", "upload_type": "resumable", "caption": pkg["caption"]})["id"]
    upload = urllib.request.Request(
        f"https://rupload.facebook.com/ig-api-upload/{version}/{container}",
        data=video.read_bytes(), method="POST",
        headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(video.stat().st_size)})
    with urllib.request.urlopen(upload, timeout=900) as resp:
        if not json.loads(resp.read()).get("success"):
            raise PublishError("Instagram did not accept the upload.")

    for _ in range(10):  # Meta suggests checking about once a minute, up to 5 minutes
        status = _graph("GET", f"{base}/{container}?fields=status_code", token).get("status_code")
        if status == "FINISHED":
            break
        if status in ("ERROR", "EXPIRED"):
            raise PublishError(f"Instagram processing failed: {status}")
        time.sleep(30)
    else:
        raise PublishError("Instagram is still processing the reel. Check the app before retrying.")
    return _graph("POST", f"{base}/{ig_id}/media_publish", token, {"creation_id": container})["id"]


UPLOADERS = {"youtube": upload_youtube, "instagram": upload_instagram}


def publish(store: Store, video_id: int, platform: str, profile: dict[str, Any], *, confirmed: bool) -> str:
    video = store.get_video(video_id)
    if video["status"] != "approved":
        raise PermissionError(f"Video {video_id} is not approved (gate G4). Run: mira approve video {video_id}")
    if not confirmed:
        raise PermissionError("Gate G5: add --yes to confirm posting to this platform.")
    path = Path(video["output_path"])
    pkg = build_package(store.get_script(video["script_id"]), platform, profile)

    store.record_g5(video_id, platform)
    store.start_publication(video_id, platform)
    try:
        remote_id = UPLOADERS[platform](path, pkg)
    except PublishError as exc:
        store.finish_publication(video_id, platform, "failed", detail=str(exc))
        raise
    except Exception as exc:  # network cut mid-upload: outcome unknown, do not retry blindly
        store.finish_publication(video_id, platform, "unknown", detail=type(exc).__name__)
        raise PublishError(f"Upload outcome unknown ({type(exc).__name__}). Check {platform} before retrying.") from exc
    store.finish_publication(video_id, platform, "published", remote_id=remote_id)
    return remote_id
