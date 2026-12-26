"""GitHub issues that tell you when a daily post needs you. Each title is used once, so you never get it twice.

  - a place (main Instagram, LinkedIn, Facebook, Soulnity Instagram) failed twice today, or gave no clear answer
  - the LinkedIn or Instagram token runs out within 7 days

LinkedIn doesn't tell a normal app when its token ends, so you save the date as the repository variable
LINKEDIN_TOKEN_EXPIRES (like 2027-02-20). Instagram is asked directly; IG_TOKEN_EXPIRES is only used if that fails.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import urllib.parse
from typing import Any, Callable

from . import cloud, crosspost
from .http import request
from .safety import redact

log = logging.getLogger("mira.alerts")
WARN_DAYS = 7
RENEW = {
    "LinkedIn": ("1. Open https://www.linkedin.com/developers/tools/oauth/token-generator and pick your app.\n"
                 "2. Tick openid, profile and w_member_social, and make a new token.\n"
                 "3. On GitHub, open Settings > Secrets and variables > Actions. Under Secrets, replace LINKEDIN_ACCESS_TOKEN.\n"
                 "4. Under Variables, set LINKEDIN_TOKEN_EXPIRES to the date 60 days from today, like 2027-02-20.\n"
                 "5. Put the new token in .env on your laptop too."),
    "Instagram": ("1. Open https://developers.facebook.com/tools/explorer/ and pick your app.\n"
                  "2. Make a new token with the same permissions as before, for both Pages, then make it long-lived "
                  "(Access Token Debugger > Extend Access Token).\n"
                  "3. On GitHub, open Settings > Secrets and variables > Actions and replace IG_ACCESS_TOKEN.\n"
                  "4. Put the new token in .env on your laptop too."),
}


def _date(text: str | None) -> dt.date | None:
    try:
        return dt.date.fromisoformat((text or "").strip()[:10])
    except ValueError:
        return None


def instagram_expiry(env: dict[str, str], call: Callable[..., bytes] = request) -> dt.date | None:
    """When the Instagram token stops working: its own end, or the end of its data access, whichever is first."""
    token = (env.get("IG_ACCESS_TOKEN") or "").strip()
    if token:
        try:                                  # sent as a form, so the token is never part of an address
            data = json.loads(call(f"https://graph.facebook.com/{env.get('IG_GRAPH_VERSION') or 'v26.0'}/debug_token",
                                   method="POST", retries=2, headers={"Authorization": f"Bearer {token}"},
                                   data=urllib.parse.urlencode({"method": "get", "input_token": token}).encode()))["data"]
            ends = [int(data[k]) for k in ("expires_at", "data_access_expires_at") if data.get(k)]
            if ends:
                return dt.datetime.fromtimestamp(min(ends), cloud.IST).date()
        except Exception as exc:  # noqa: BLE001 - then the saved date is used
            log.warning("Couldn't ask when the Instagram token ends: %s", redact(str(exc), env)[:200])
    return _date(env.get("IG_TOKEN_EXPIRES"))


def wanted(o: Any, auto: str, now: dt.datetime, call: Callable[..., bytes] = request) -> list[tuple[str, str]]:
    """(title, text) of every issue that should exist now."""
    out = []
    for extra in (False, True):                # today's own post, then the extra one
        day = cloud.load(o.settings.data_dir, auto, extra)["day"]
        if day.get("date") != now.date().isoformat():
            continue
        what, again = ("the extra post", "Run it again with \"extra\" ticked if you still want it.") if extra \
            else ("today's post", "Mira tries again tomorrow.")
        for place, spot in (day.get("places") or {}).items():
            name = cloud.place_name(auto, place)
            if spot["status"] == "unclear":
                out.append((f"Mira: check {name} for {day['date']}" + (" (extra post)" if extra else ""),
                            f"Mira can't tell if {what} is on {name}, so it won't try again.\n\nReason: {spot['why']}\n\n"
                            "Please look there yourself. If the post isn't there, you can post it by hand."))
            elif spot["status"] == "failed" and spot.get("tries", 0) >= cloud.TRIES:
                out.append((f"Mira: {name} didn't post on {day['date']}" + (" (extra post)" if extra else ""),
                            f"{what[0].upper() + what[1:]} didn't go out on {name} after {spot['tries']} tries. {again}\n\n"
                            f"Reason: {spot['why']}"))
    if auto != "main":                         # both automations use the same tokens: one of them looks
        return out
    ends = [("Instagram", instagram_expiry(o.env, call))]
    if "linkedin" in crosspost.targets(o.env, "main"):
        date = _date(o.env.get("LINKEDIN_TOKEN_EXPIRES"))
        ends.append(("LinkedIn", date))
        if not date:
            out.append(("Mira: save the date your LinkedIn token ends",
                        "LinkedIn posting is on, but Mira doesn't know when the token ends (60 days after you made it).\n\nOn GitHub, "
                        "open Settings > Secrets and variables > Actions > Variables and add LINKEDIN_TOKEN_EXPIRES, like 2027-02-20."))
    for name, date in ends:
        if date and (date - now.date()).days <= WARN_DAYS:
            out.append((f"Mira: renew your {name} token before {date.isoformat()}",
                        f"Your {name} token ends on {date.isoformat()}. After that, Mira can't post to {name}.\n\n{RENEW[name]}"))
    return out


def tell(o: Any, auto: str = "main", now: dt.datetime | None = None, call: Callable[..., bytes] = request) -> str:
    """Open the issues that don't exist yet."""
    issues = wanted(o, auto, now or cloud.now_ist(), call)
    if not issues:
        return "Nothing to tell you."
    repo, token = (o.env.get("GITHUB_REPOSITORY") or "").strip(), (o.env.get("GH_TOKEN") or "").strip()
    if not (repo and token):
        return "Would open: " + "; ".join(title for title, _ in issues)
    base = f"https://api.github.com/repos/{repo}/issues"
    head = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    there = {i.get("title") for i in json.loads(call(f"{base}?state=all&per_page=100", headers=head, retries=2))}
    opened = []
    for title, body in issues:
        if title not in there:
            run = (o.env.get("MIRA_RUN_URL") or "").strip()
            text = redact(body + (f"\n\nThe run: {run}" if run else ""), o.env)
            call(base, method="POST", headers=head, json_body={"title": title, "body": text}, retries=1)
            opened.append(title)
    return "Opened: " + "; ".join(opened) if opened else "You already have an issue for this."
