#!/usr/bin/env python3
"""post-watcher: new TikTok / YouTube post -> ntfy push with the link, a pin comment and a campaign button.

Runs on GitHub Actions. All account details live in repository secrets; this repo stores only hashed post ids.
The pure decision logic (matching, pairing, classification) is separated from the network code so it can be
unit-tested without any secrets or network access (see tests/).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

# --- tunables --------------------------------------------------------------------------------------------------
HISTORY_TTL = 2 * 86400    # how long recent-post and catch-all history is kept
LIVE_TTL = 6 * 3600        # after this a clip is too old to warn about a missing platform
PAIR_WINDOW = 15 * 60      # TT + YT of one clip go live at the same scheduled time
ANY_HIT_WINDOW = 3 * 3600  # a catch-all hit on the other platform within this window pairs the clip
MISSING_GRACE = 20 * 60    # wait this long before warning that a platform is missing
PLAYLIST_DEPTH = 6         # newest N posts checked per source

DEFAULT_NO_CAMPAIGN = ["whistlin", "koenigsegg", "regera", "#dasgasdom3", "dasgasd3m", "dasgas dom",
                       "dom live on kick", "yourrage"]
PLATFORMS = ("YouTube", "TikTok")


# --- pure logic (unit-tested) ----------------------------------------------------------------------------------
def hash_id(value: str) -> str:
    """Only short hashes of post ids are stored, so the repo never lists which accounts are watched."""
    return hashlib.sha256(value.encode()).hexdigest()[:16]


def other_platform(platform: str) -> str:
    return "TikTok" if platform == "YouTube" else "YouTube"


def catchall(key: str | None) -> bool:
    """Catch-all entries are exactly '<streamer>-any' (a clip slug can end in '-any' too, e.g. 'trusts-any')."""
    return bool(re.fullmatch(r"[a-z0-9]+-any", key or ""))


def match(title: str, kit: dict) -> tuple[str | None, dict]:
    """Most specific kit entry for a post title.

    A clip's own entry beats the streamer catch-all (*-any), and among clip entries the longest matching phrase
    wins, so the TikTok and YouTube posts of one clip land on the same entry. Scored by total matched text, so two
    real hits ('defends' + 'foltyn') beat one shared word from another clip ('instantly').
    """
    t, best = title.lower(), None
    for key, entry in kit.items():
        hits = [m for m in entry.get("match", []) if m.lower() in t]
        if hits:
            score = (not catchall(key), sum(len(m) for m in hits), len(hits))
            if best is None or score > best[0]:
                best = (score, key, entry)
    return (best[1], best[2]) if best else (None, {})


def parse_ytdlp(stdout: str) -> list[tuple[str, str]]:
    """yt-dlp prints '<id>\\t<title>' per line."""
    return [tuple(line.split("\t", 1)) for line in stdout.splitlines() if "\t" in line]


def parse_rss(xml: str) -> list[tuple[str, str]]:
    """(id, title) pairs from a YouTube channel feed."""
    ids = re.findall(r"<yt:videoId>([^<]+)</yt:videoId>", xml)
    titles = re.findall(r"<entry>.*?<title>([^<]*)</title>", xml, re.S)
    return list(zip(ids, titles, strict=False))


def parse_campaign(data: dict) -> dict:
    """{"closed": bool, "platforms": set | None} from a Content Rewards campaign object."""
    pay = (data.get("configuration") or {}).get("payoutModel") or []
    return {
        "closed": bool(data.get("submissionsClosedAt")) or data.get("status") not in (None, "active"),
        "platforms": {x["platform"].lower() for x in pay if x.get("platform")} or None,
    }


def submitted_ids(ntfy_json_lines: str) -> set[str]:
    """Post ids already reported as submitted ("Auto-submitted" / "SUBMITTED" pushes) on the ntfy topic."""
    done: set[str] = set()
    for line in ntfy_json_lines.splitlines():
        if not line.strip():
            continue
        msg = json.loads(line)
        if any(w in (msg.get("title") or "") for w in ("Auto-submitted", "SUBMITTED")):
            done.update(re.findall(r"(?:video/|shorts/)([\w-]+)", msg.get("message") or ""))
    return done


def load_state(raw: str, now: float) -> tuple[dict, bool]:
    """Parse seen.json, drop expired history. Returns (state, first_run)."""
    seen = json.loads(raw or "{}")
    first = not seen
    seen.setdefault("_live", {})      # {kit_key: {"TikTok": ts, "YouTube": ts}}
    seen.setdefault("_warned", [])    # kit keys already warned about
    # posts only a streamer catch-all matched: [campaign hash, platform, ts]
    seen["_any_hits"] = [h for h in seen.get("_any_hits", []) if now - h[2] < HISTORY_TTL]
    # every new post: [platform, ts]
    seen["_recent"] = [h for h in seen.get("_recent", []) if now - h[1] < HISTORY_TTL]
    return seen, first


def classify_post(vid: str, title: str, key: str | None, campaign_url: str, no_campaign: list[str],
                  is_submitted: Callable[[str], bool], is_closed: Callable[[str], bool]) -> str:
    """What to do with one new post. Callables keep the network lookups lazy.

    Returns one of: "already_submitted", "views_only", "unmatched_closed", "closed_notice", "submit".
    """
    if is_submitted(vid):
        return "already_submitted"
    if any(k in title.lower() for k in no_campaign):
        return "views_only"
    if is_closed(campaign_url):
        return "closed_notice" if key else "unmatched_closed"
    return "submit"


def missing_warnings(seen: dict, kit: dict, default_campaign: str, found: dict, now: float,
                     campaign_info: Callable[[str], dict]) -> list[tuple[str, str, str]]:
    """Clips live on one platform but not the other. Returns [(kit_key, have, missing)] and expires old entries."""
    live, warned, recent, anyhits = seen["_live"], seen["_warned"], seen["_recent"], seen["_any_hits"]
    for key in [k for k, p in live.items() if now - max(p.values()) > LIVE_TTL]:
        live.pop(key)
    out = []
    for key, plats in live.items():
        if len(plats) >= 2 or key in warned or catchall(key):
            continue
        have, ts = next(iter(plats.items()))
        missing = other_platform(have)
        cr = kit.get(key, {}).get("campaign", default_campaign)
        if any(p == missing and abs(t - ts) < PAIR_WINDOW for p, t in recent):
            continue  # something went live on the other platform at the same time: that is its pair
        if any(c == hash_id(cr) and p == missing and abs(t - ts) < ANY_HIT_WINDOW for c, p, t in anyhits):
            continue  # the other post went live too, it only matched the streamer catch-all
        pays = campaign_info(cr)["platforms"]
        if pays and missing.lower() not in pays:
            continue  # campaign doesn't pay on that platform, nothing is missing
        if now - ts >= MISSING_GRACE and found.get(missing):
            out.append((key, have, missing))
    return out


# --- network ---------------------------------------------------------------------------------------------------
def fetch_ytdlp(url: str) -> list[tuple[str, str]]:
    r = subprocess.run(["yt-dlp", "--flat-playlist", "--playlist-end", str(PLAYLIST_DEPTH),
                        "--print", "%(id)s\t%(title)s", url], capture_output=True, text=True, timeout=120)
    return parse_ytdlp(r.stdout)


def fetch_rss(channel_id: str) -> list[tuple[str, str]]:
    try:
        url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
        return parse_rss(urllib.request.urlopen(url, timeout=30).read().decode())
    except Exception:
        return []


_campaigns: dict[str, dict] = {}


def campaign(cr_url: str) -> dict:
    """Campaign status from Content Rewards' public API. Unknown (network error, odd reply) counts as open with
    unknown platforms, so a real alert is never lost. Ended campaigns answer 404."""
    m = re.search(r"campaigns/([0-9a-f-]{36})", cr_url or "")
    if not m:
        return {"closed": False, "platforms": None}
    cid = m.group(1)
    if cid not in _campaigns:
        info = {"closed": False, "platforms": None}
        try:
            req = urllib.request.Request(f"https://contentrewards.com/api/campaign/campaigns/{cid}",
                                         headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
            info = parse_campaign(json.loads(urllib.request.urlopen(req, timeout=20).read()).get("data") or {})
        except urllib.error.HTTPError as e:
            info["closed"] = e.code == 404
        except Exception:
            pass
        _campaigns[cid] = info
    return _campaigns[cid]


_submitted: set[str] | None = None


def auto_submitted(topic: str) -> set[str]:
    """Post ids the desktop companion already submitted in the last 12 h (cached for this run)."""
    global _submitted
    if _submitted is None:
        try:
            r = urllib.request.urlopen(f"https://ntfy.sh/{topic}/json?poll=1&since=12h", timeout=20).read().decode()
            _submitted = submitted_ids(r)
        except Exception:
            _submitted = set()
    return _submitted


def push(topic: str, title: str, msg: str, click: str, actions: list[str],
         priority: str = "urgent", tags: str = "rotating_light") -> None:
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=msg.encode(), method="POST", headers={
        "Title": title.encode("utf-8").decode("latin-1", "ignore") or "New post",
        "Priority": priority, "Tags": tags, "Click": click,
        "Actions": "; ".join(actions)})
    urllib.request.urlopen(req, timeout=30)


# --- run -------------------------------------------------------------------------------------------------------
def main() -> None:
    cfg = json.loads(os.environ["WATCH_CONFIG"])
    topic = os.environ["NTFY_TOPIC"]
    sources = {
        "YouTube": f"https://www.youtube.com/@{cfg['youtube']}/shorts",
        "TikTok": f"https://www.tiktok.com/@{cfg['tiktok']}",
    }
    links = {"YouTube": "https://www.youtube.com/shorts/{id}",
             "TikTok": "https://www.tiktok.com/@" + cfg["tiktok"] + "/video/{id}"}
    default_cr = cfg["campaign"]
    kit = cfg.get("kit", {})
    no_campaign = [k.lower() for k in cfg.get("no_campaign", DEFAULT_NO_CAMPAIGN)]

    state_file = Path("seen.json")
    seen, first = load_state(state_file.read_text() if state_file.exists() else "", time.time())
    live, recent, anyhits = seen["_live"], seen["_recent"], seen["_any_hits"]

    found: dict[str, list[tuple[str, str]]] = {}
    for platform, src in sources.items():
        items = fetch_ytdlp(src)
        if platform == "YouTube":
            known = {vid for vid, _ in items}
            items += [i for i in fetch_rss(cfg["yt_channel"]) if i[0] not in known]
        found[platform] = items

    for platform, items in found.items():
        if not items:
            print(f"{platform}: nothing loaded (blocked or empty), will retry")
            continue
        old = set(seen.get(platform, []))
        for vid, title in items:
            if hash_id(vid) in old or first:
                continue  # first run only records what is already there
            url = links[platform].format(id=vid)
            now = int(time.time())
            recent.append([platform, now])
            key, hit = match(title, kit)
            cr = hit.get("campaign", default_cr)
            if key and not catchall(key):  # catch-alls can't tell clips apart, so no pairing check for them
                live.setdefault(key, {}).setdefault(platform, now)
            elif key:
                anyhits.append([hash_id(cr), platform, now])
            pin = hit.get("pinned_comment", "ask a question in the comments")

            action = classify_post(vid, title, key, cr, no_campaign,
                                   lambda v: v in auto_submitted(topic), lambda c: campaign(c)["closed"])
            if action == "closed_notice":
                push(topic, f"{platform} post live - campaign paused, nothing to submit",
                     f"{title[:80]}\n\nLink: {url}\n\nThis campaign isn't taking submissions right now, so there's "
                     f"nothing to submit. Just pin the comment: {pin}",
                     url, [f"view, Open post, {url}"], priority="default", tags="pause_button")
            elif action == "submit":
                msg = (f"{title[:80]}\n\nLink: {url}\n\n1) Submit this link on Content Rewards (30 min!)\n"
                       f"2) Also submit your {other_platform(platform)} post\n3) Pin comment: {pin}")
                push(topic, f"NEW {platform} post live - submit now!", msg, url,
                     [f"view, Content Rewards, {cr}", f"view, Open post, {url}"])
            print(action, platform, vid)
        seen[platform] = sorted(old | {hash_id(v) for v, _ in items})

    for key, have, missing in missing_warnings(seen, kit, default_cr, found, time.time(), campaign):
        entry = kit.get(key, {})
        cr = entry.get("campaign", default_cr)
        name = re.sub(r"#\w+", "", entry.get("youtube_title") or entry.get("tiktok_caption") or key).strip()[:70]
        then = "" if campaign(cr)["closed"] else ", then submit the link"
        push(topic, f"WARNING: {missing} post missing!",
             f"\"{name}\" is live on {have} but NOT on {missing}.\n\nUpload it to {missing} now (same file){then}.",
             default_cr, [f"view, Content Rewards, {cr}"])
        seen["_warned"].append(key)
        print("warned missing", missing, key)

    state_file.write_text(json.dumps(seen, indent=1))


if __name__ == "__main__":
    main()
