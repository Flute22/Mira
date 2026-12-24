"""After a post is up on Instagram, put the same thing on your Facebook Page and your LinkedIn profile.

Off until you say so: MIRA_CROSSPOST=facebook,linkedin in .env (and as a GitHub Secret for the cloud).
  facebook  the Page linked to that space's Instagram account, with your IG_ACCESS_TOKEN (pages_manage_posts)
  linkedin  your own profile, with LINKEDIN_ACCESS_TOKEN (openid, profile, w_member_social). Main account only,
            never Soulnity. LinkedIn's token lasts 60 days.
A failure here never changes the Instagram result and is never retried by itself.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from .http import HttpError
from .safety import redact

log = logging.getLogger("mira.crosspost")
NAMES = {"facebook": "Facebook", "linkedin": "LinkedIn"}
LINKEDIN_VERSION = "202611"                  # LinkedIn retires a version after about a year


class Unclear(RuntimeError):
    """The last step got no clear answer, so the post may be up. Never tried again by itself: look first."""


def targets(env: dict[str, str], space: str = "main") -> list[str]:
    wanted = [w.strip().lower() for w in (env.get("MIRA_CROSSPOST") or "").split(",")]
    return [n for n in NAMES if n in wanted and (n == "facebook" or space == "main")]


def _send(url: str, **kw: Any) -> tuple[int, dict[str, str], bytes]:
    from .agents.agent6_seo_publishing import _call
    return _call(url, **kw)


def _data(reply: tuple[int, dict[str, str], bytes]) -> dict[str, Any]:
    return json.loads(reply[2] or b"{}")


def _last_step(name: str, post: Callable[[], Any]) -> Any:
    """The one call that makes a post public. A clear no is raised as it is; anything else means it may be up."""
    try:
        return post()
    except HttpError as exc:
        if exc.status and 400 <= exc.status < 500 and exc.status != 408 and '"is_transient":true' not in str(exc).replace(" ", ""):
            raise
        raise Unclear(f"{name} gave no clear answer, so the post may be up: {exc}") from exc
    except Exception as exc:
        raise Unclear(f"{name} gave no clear answer, so the post may be up: {exc}") from exc


def _multipart(fields: dict[str, str], file: Path, kind: str) -> tuple[bytes, str]:
    edge = secrets.token_hex(16)
    body = b"".join(f'--{edge}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                    for k, v in fields.items())
    body += (f'--{edge}\r\nContent-Disposition: form-data; name="source"; filename="{file.name}"\r\n'
             f"Content-Type: {kind}\r\n\r\n").encode() + file.read_bytes() + f"\r\n--{edge}--\r\n".encode()
    return body, f"multipart/form-data; boundary={edge}"


def facebook(files: list[Path], caption: str, env: dict[str, str], space: str, video: bool,
             send: Callable = _send) -> str:
    """Pictures go out as one post with several photos. Raises Unclear when the post may be up but Facebook gave no
    clear answer; the photos before it are uploaded hidden, so failing there leaves nothing on the Page."""
    version = env.get("IG_GRAPH_VERSION") or "v26.0"
    base = f"https://graph.facebook.com/{version}"
    ig = (env.get("IG_USER_ID" if space == "main" else "IG_USER_ID_2") or "").strip()
    page = (env.get("FB_PAGE_ID_MAIN" if space == "main" else "FB_PAGE_ID") or "").strip()
    token = (env.get("FB_PAGE_TOKEN") or "").strip() if space != "main" else ""
    if not (page and token):
        auth = {"Authorization": f"Bearer {(env.get('IG_ACCESS_TOKEN') or '').strip()}"}
        found = _data(send(f"{base}/me/accounts?fields=id,access_token,instagram_business_account", headers=auth))
        for p in found.get("data", []):
            if p.get("id") == page or (not page and (p.get("instagram_business_account") or {}).get("id") == ig):
                page, token = p["id"], p.get("access_token", "")
                break
    if not (page and token):
        raise ValueError("No Facebook Page token. IG_ACCESS_TOKEN needs pages_show_list and pages_manage_posts.")
    auth = {"Authorization": f"Bearer {token}"}

    def upload(url: str, fields: dict[str, str], file: Path, kind: str) -> str:
        body, content = _multipart(fields, file, kind)
        return _data(send(url, method="POST", headers={**auth, "Content-Type": content}, data=body,
                          timeout=900))["id"]

    if video:
        done = upload(f"https://graph-video.facebook.com/{version}/{page}/videos", {"description": caption},
                      files[0], "video/mp4")
    else:
        form = {"message": caption}
        for i, f in enumerate(files):
            photo = upload(f"{base}/{page}/photos", {"published": "false"}, f, "image/jpeg")
            form[f"attached_media[{i}]"] = json.dumps({"media_fbid": photo})
        done = _last_step("Facebook", lambda: _data(send(f"{base}/{page}/feed", method="POST", headers=auth,
                                                         data=urllib.parse.urlencode(form).encode()))["id"])
    return f"https://www.facebook.com/{done}"


def pdf(slides: list[Path], out: Path, title: str = "") -> Path:
    """The slides as one PDF, a page each: LinkedIn shows it as a post people swipe through."""
    from PIL import Image
    first, *rest = [Image.open(f).convert("RGB") for f in slides]
    first.save(out, "PDF", save_all=True, append_images=rest, resolution=150, quality=95, title=title)
    return out


def _wait_for_document(urn: str, head: dict[str, str], send: Callable, sleep: Callable[[float], None]) -> None:
    """Wait until LinkedIn has read the PDF (up to a minute). A token that may only post can't always ask, so
    then it just waits a little."""
    for _ in range(12):
        sleep(5)
        try:
            status = _data(send("https://api.linkedin.com/rest/documents/" + urllib.parse.quote(urn, safe=""),
                                headers=head)).get("status")
        except HttpError as exc:
            log.info("Couldn't ask LinkedIn about the PDF: %s", exc)
            sleep(10)
            return
        if status == "AVAILABLE":
            return
        if status == "PROCESSING_FAILED":
            raise ValueError("LinkedIn couldn't read the PDF.")


def linkedin(files: list[Path], caption: str, env: dict[str, str], space: str, video: bool,
             send: Callable = _send, title: str = "", sleep: Callable[[float], None] = time.sleep) -> str:
    """One PDF goes out as a document people swipe through; pictures as a multi-image post. Raises Unclear when
    the post may be up but LinkedIn gave no clear answer."""
    if space != "main":
        raise ValueError("Only the main account goes to LinkedIn.")
    token = (env.get("LINKEDIN_ACCESS_TOKEN") or "").strip()
    if not token:
        raise ValueError("Add LINKEDIN_ACCESS_TOKEN to .env.")
    auth = {"Authorization": f"Bearer {token}"}
    head = {**auth, "Linkedin-Version": env.get("LINKEDIN_VERSION") or LINKEDIN_VERSION,
            "X-Restli-Protocol-Version": "2.0.0", "Content-Type": "application/json"}
    owner = "urn:li:person:" + _data(send("https://api.linkedin.com/v2/userinfo", headers=auth))["sub"]

    def api(path: str, body: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return send(f"https://api.linkedin.com/rest/{path}", method="POST", headers=head,
                    data=json.dumps(body).encode())

    def put(url: str, data: bytes) -> tuple[int, dict[str, str], bytes]:
        return send(url, method="PUT", headers={**auth, "Content-Type": "application/octet-stream"}, data=data,
                    timeout=900)

    if video:
        whole = files[0].read_bytes()
        start = _data(api("videos?action=initializeUpload", {"initializeUploadRequest": {
            "owner": owner, "fileSizeBytes": len(whole), "uploadCaptions": False,
            "uploadThumbnail": False}}))["value"]
        parts = []
        for step in start["uploadInstructions"]:
            reply = put(step["uploadUrl"], whole[step["firstByte"]:step["lastByte"] + 1])
            parts.append({k.lower(): v for k, v in reply[1].items()}["etag"])
        api("videos?action=finalizeUpload", {"finalizeUploadRequest": {
            "video": start["video"], "uploadToken": start.get("uploadToken", ""), "uploadedPartIds": parts}})
        content = {"media": {"id": start["video"]}}
    elif files[0].suffix.lower() == ".pdf":
        start = _data(api("documents?action=initializeUpload", {"initializeUploadRequest": {"owner": owner}}))["value"]
        put(start["uploadUrl"], files[0].read_bytes())
        _wait_for_document(start["document"], head, send, sleep)
        content = {"media": {"id": start["document"], "title": (title or "Swipe through")[:100]}}
    else:
        images = []
        for f in files[:20]:
            start = _data(api("images?action=initializeUpload", {"initializeUploadRequest": {"owner": owner}}))["value"]
            put(start["uploadUrl"], f.read_bytes())
            images.append(start["image"])
        content = ({"media": {"id": images[0]}} if len(images) == 1 else
                   {"multiImage": {"images": [{"id": i, "altText": f"Slide {n}"} for n, i in enumerate(images, 1)]}})
    # LinkedIn reads these characters as markup, so each is escaped (# stays, for the hashtags)
    text = re.sub(r"([\\|{}@\[\]()<>*_~])", r"\\\1", caption)[:2900].rstrip("\\")
    body = {"author": owner, "commentary": text, "visibility": "PUBLIC", "content": content,
            "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
            "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False}
    try:
        reply = _last_step("LinkedIn", lambda: api("posts", body))
    except HttpError as exc:
        if "DUPLICATE_POST" in str(exc):           # LinkedIn already has this exact post
            return ""
        raise
    made = {k.lower(): v for k, v in reply[1].items()}.get("x-restli-id", "")
    return f"https://www.linkedin.com/feed/update/{made}/" if made else ""


def share(files: list[Path], caption: str, env: dict[str, str], space: str = "main", video: bool = False,
          send: Callable = _send) -> dict[str, dict[str, str]]:
    """{name: {"link": ..} or {"problem": ..}} for every place switched on. Never raises."""
    out: dict[str, dict[str, str]] = {}
    for name in targets(env, space):
        try:
            post = facebook if name == "facebook" else linkedin
            out[name] = {"link": post(files, caption, env, space, video, send=send)}
        except Exception as exc:  # noqa: BLE001 - Instagram is already up; this is only noted
            out[name] = {"problem": redact(str(exc), env)[:200]}
            log.warning("%s post failed: %s", NAMES[name], out[name]["problem"])
    return out


def said(out: dict[str, dict[str, str]]) -> str:
    return "".join(f" Also on {NAMES[n]}." if "link" in r else f" {NAMES[n]} didn't go out: {r['problem']}"
                   for n, r in out.items())
