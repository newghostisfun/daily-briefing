#!/usr/bin/env python3
"""Publish one validated, archived regional risk snapshot per UTC day."""
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

REGIONS = ("North America", "Europe", "Asia", "Africa", "South America", "Oceania", "Antarctica")
LEVELS = {"green": "🟢", "amber": "🟠", "red": "🔴"}
ROOT = Path(__file__).resolve().parent.parent
REPORT_ROOT = ROOT / "signals" / "global-threat"
PUBLIC_ROOT = "https://github.com/newghostisfun/daily-briefing/blob/main/signals/global-threat"
PDS = "https://bsky.social/xrpc/"
COLLECTION = "app.bsky.feed.post"


def report_metadata(path, day):
    """Read only well-formed, complete same-day reports; never infer a colour."""
    raw = path.read_text(encoding="utf-8")
    match = re.match(r"\A<!-- TANK-RATINGS\n(.*?)\n-->\n", raw, re.S)
    if not match:
        raise ValueError("Missing TANK-RATINGS metadata")
    data = json.loads(match.group(1))
    if data.get("date_utc") != day.isoformat():
        raise ValueError("Report date does not match the UTC posting date")
    ratings = data.get("regions", {})
    if not isinstance(ratings, dict) or set(ratings) != set(REGIONS):
        raise ValueError("All seven named continents must be assessed")
    for name in REGIONS:
        rating = ratings[name]
        if rating.get("level") not in LEVELS:
            raise ValueError(f"Missing or unrecognised level for {name}")
        checked = datetime.fromisoformat(rating["checked_at"].replace("Z", "+00:00"))
        if checked.tzinfo is None or checked.astimezone(timezone.utc).date() != day:
            raise ValueError(f"Missing or stale check for {name}")
        if not re.search(r"^## " + re.escape(name) + r"\s*$", raw, re.M):
            raise ValueError(f"Missing public synopsis heading for {name}")
    return ratings


def make_post(day, ratings):
    text = f"🚦 Global threat snapshot | {day.isoformat()}\n"
    facets = []
    for i, name in enumerate(REGIONS):
        if i:
            text += " | "
        text += LEVELS[ratings[name]["level"]] + " "
        start = len(text.encode("utf-8"))
        text += name
        end = len(text.encode("utf-8"))
        url = f"{PUBLIC_ROOT}/{day.isoformat()}.md#{name.lower().replace(' ', '-')}"
        facets.append({"index": {"byteStart": start, "byteEnd": end}, "features": [{"$type": "app.bsky.richtext.facet#link", "uri": url}]})
    text += "\n🟢 Stable 🟠 Elevated 🔴 Acute\n"
    start = len(text.encode("utf-8"))
    text += "#tank"
    facets.append({"index": {"byteStart": start, "byteEnd": len(text.encode('utf-8'))}, "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": "tank"}]})
    if len(text) > 300 or len(text.encode("utf-8")) > 3000:
        raise ValueError("Post exceeds Bluesky length bounds")
    return text, facets


def record_key(day):
    """Stable valid timestamp identifier per day to make retries idempotent."""
    anchor = datetime(day.year, day.month, day.day, 22, tzinfo=timezone.utc)
    micros = int(anchor.timestamp()) * 1_000_000
    value = (micros << 10) | 381
    alphabet = "234567abcdefghijklmnopqrstuvwxyz"
    return "".join(alphabet[(value >> (5 * n)) & 31] for n in reversed(range(13)))


def xrpc(method, *, body=None, params=None, token=None):
    url = PDS + method + ("?" + urlencode(params) if params else "")
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    try:
        with urlopen(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as exc:
        # A missing record is the only expected failure; never log credentials or response bodies.
        if method == "com.atproto.repo.getRecord" and exc.code in (400, 404):
            try:
                error = json.load(exc).get("error")
            except (ValueError, TypeError):
                error = None
            if error == "RecordNotFound":
                return None
        raise RuntimeError(f"Bluesky {method} returned HTTP {exc.code}") from None


def publish(day, text, facets):
    handle = os.environ.get("BLUESKY_HANDLE", "").strip()
    password = os.environ.get("BLUESKY_APP_PASSWORD", "").strip()
    if not handle or not password:
        raise RuntimeError("Bluesky posting credentials unavailable")
    session = xrpc("com.atproto.server.createSession", body={"identifier": handle, "password": password})
    token, did = session.get("accessJwt"), session.get("did")
    if not token or not did:
        raise RuntimeError("Bluesky login failed")
    key = record_key(day)
    locator = {"repo": did, "collection": COLLECTION, "rkey": key}
    existing = xrpc("com.atproto.repo.getRecord", params=locator, token=token)
    if existing:
        if existing.get("value", {}).get("text") != text:
            raise RuntimeError("A different post already occupies today's record key; not overwritten")
        print("Already published:", existing.get("uri"))
        return
    record = {"$type": COLLECTION, "text": text, "facets": facets, "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
    result = xrpc("com.atproto.repo.createRecord", body={**locator, "record": record}, token=token)
    if not result.get("uri") or not result.get("cid"):
        raise RuntimeError("Bluesky publication receipt incomplete")
    print("Published:", result["uri"])


def main():
    day = datetime.now(timezone.utc).date()
    path = REPORT_ROOT / (day.isoformat() + ".md")
    if not path.is_file():
        print("No completed seven-continent report for today's UTC date; no post sent.")
        return
    ratings = report_metadata(path, day)
    text, facets = make_post(day, ratings)
    if "--dry-run" in sys.argv:
        print(text)
        return
    publish(day, text, facets)


if __name__ == "__main__":
    main()
