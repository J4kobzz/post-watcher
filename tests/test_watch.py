"""Unit tests for the pure decision logic in watch.py. No secrets or network needed."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import watch  # noqa: E402

CR = "https://contentrewards.com/campaigns/00000000-0000-0000-0000-000000000000"
OPEN = lambda _url: {"closed": False, "platforms": None}  # noqa: E731

KIT = {
    "streamer-any": {"match": ["streamer"]},
    "big-save": {"match": ["defends", "foltyn"], "youtube_title": "He defends it #shorts"},
    "instant-win": {"match": ["instantly"]},
}


# --- hashing / helpers -----------------------------------------------------------------------------------------
def test_hash_id_is_short_and_stable():
    assert watch.hash_id("abc") == watch.hash_id("abc")
    assert len(watch.hash_id("abc")) == 16
    assert watch.hash_id("abc") != watch.hash_id("abd")


def test_other_platform():
    assert watch.other_platform("YouTube") == "TikTok"
    assert watch.other_platform("TikTok") == "YouTube"


def test_catchall_only_exact_streamer_any():
    assert watch.catchall("streamer-any")
    assert not watch.catchall("trusts-any-clip")
    assert not watch.catchall("big-save")
    assert not watch.catchall(None)


# --- matching --------------------------------------------------------------------------------------------------
def test_match_none():
    assert watch.match("cooking video", KIT) == (None, {})


def test_specific_entry_beats_catchall():
    key, _ = watch.match("Streamer defends the goal", KIT)
    assert key == "big-save"


def test_catchall_used_when_nothing_specific():
    key, _ = watch.match("Streamer goes outside", KIT)
    assert key == "streamer-any"


def test_two_real_hits_beat_one_shared_word():
    key, _ = watch.match("Foltyn instantly defends", KIT)
    assert key == "big-save"


def test_match_is_case_insensitive():
    key, _ = watch.match("FOLTYN", KIT)
    assert key == "big-save"


# --- parsing ---------------------------------------------------------------------------------------------------
def test_parse_ytdlp_skips_junk_lines():
    out = "abc\tFirst title\nWARNING: something\nxyz\tTitle\twith tab\n"
    assert watch.parse_ytdlp(out) == [("abc", "First title"), ("xyz", "Title\twith tab")]


def test_parse_rss():
    xml = ("<feed><title>Channel</title>"
           "<entry><yt:videoId>id1</yt:videoId><title>One</title></entry>"
           "<entry><yt:videoId>id2</yt:videoId><title>Two</title></entry></feed>")
    assert watch.parse_rss(xml) == [("id1", "One"), ("id2", "Two")]


def test_parse_campaign_open_with_platforms():
    data = {"status": "active", "configuration": {"payoutModel": [{"platform": "TikTok"}, {"platform": "YouTube"}]}}
    assert watch.parse_campaign(data) == {"closed": False, "platforms": {"tiktok", "youtube"}}


def test_parse_campaign_closed():
    assert watch.parse_campaign({"status": "paused"})["closed"]
    assert watch.parse_campaign({"status": "active", "submissionsClosedAt": "2026-01-01"})["closed"]
    assert watch.parse_campaign({}) == {"closed": False, "platforms": None}


def test_submitted_ids():
    lines = "\n".join(json.dumps(m) for m in [
        {"title": "Auto-submitted", "message": "https://www.tiktok.com/@x/video/123 done"},
        {"title": "SUBMITTED", "message": "https://www.youtube.com/shorts/aB-c_9"},
        {"title": "NEW post", "message": "https://www.youtube.com/shorts/ignored"},
    ])
    assert watch.submitted_ids(lines + "\n") == {"123", "aB-c_9"}


# --- state -----------------------------------------------------------------------------------------------------
def test_load_state_first_run():
    seen, first = watch.load_state("", now=1000)
    assert first
    assert seen["_live"] == {} and seen["_warned"] == []


def test_load_state_expires_old_history():
    now = 10 * 86400
    raw = json.dumps({"YouTube": [], "_recent": [["TikTok", now - 10], ["TikTok", now - 3 * 86400]],
                      "_any_hits": [["h", "TikTok", now - 10], ["h", "TikTok", now - 3 * 86400]]})
    seen, first = watch.load_state(raw, now=now)
    assert not first
    assert seen["_recent"] == [["TikTok", now - 10]]
    assert seen["_any_hits"] == [["h", "TikTok", now - 10]]


# --- classification --------------------------------------------------------------------------------------------
def classify(title="New clip", key="big-save", submitted=(), closed=False):
    return watch.classify_post("vid1", title, key, CR, ["views only"],
                               lambda v: v in submitted, lambda _c: closed)


def test_classify_submit():
    assert classify() == "submit"


def test_classify_already_submitted_wins():
    assert classify(submitted={"vid1"}, closed=True) == "already_submitted"


def test_classify_views_only():
    assert classify(title="A Views Only post") == "views_only"


def test_classify_closed():
    assert classify(closed=True) == "closed_notice"
    assert classify(key=None, closed=True) == "unmatched_closed"


# --- missing-platform warnings ---------------------------------------------------------------------------------
NOW = 1_000_000
FOUND = {"YouTube": [("a", "t")], "TikTok": [("b", "t")]}


def state(live, recent=(), anyhits=(), warned=()):
    return {"_live": live, "_recent": list(recent), "_any_hits": list(anyhits), "_warned": list(warned)}


def test_warns_when_other_platform_missing():
    s = state({"big-save": {"TikTok": NOW - 30 * 60}})
    assert watch.missing_warnings(s, KIT, CR, FOUND, NOW, OPEN) == [("big-save", "TikTok", "YouTube")]


def test_no_warning_inside_grace_period():
    s = state({"big-save": {"TikTok": NOW - 5 * 60}})
    assert watch.missing_warnings(s, KIT, CR, FOUND, NOW, OPEN) == []


def test_no_warning_when_both_platforms_live():
    s = state({"big-save": {"TikTok": NOW - 3600, "YouTube": NOW - 3600}})
    assert watch.missing_warnings(s, KIT, CR, FOUND, NOW, OPEN) == []


def test_no_warning_twice():
    s = state({"big-save": {"TikTok": NOW - 3600}}, warned=["big-save"])
    assert watch.missing_warnings(s, KIT, CR, FOUND, NOW, OPEN) == []


def test_paired_by_simultaneous_post():
    ts = NOW - 3600
    s = state({"big-save": {"TikTok": ts}}, recent=[["YouTube", ts + 60]])
    assert watch.missing_warnings(s, KIT, CR, FOUND, NOW, OPEN) == []


def test_paired_by_catchall_hit():
    ts = NOW - 3600
    s = state({"big-save": {"TikTok": ts}}, anyhits=[[watch.hash_id(CR), "YouTube", ts + 3600]])
    assert watch.missing_warnings(s, KIT, CR, FOUND, NOW, OPEN) == []


def test_no_warning_when_campaign_does_not_pay_there():
    s = state({"big-save": {"TikTok": NOW - 3600}})
    tiktok_only = lambda _url: {"closed": False, "platforms": {"tiktok"}}  # noqa: E731
    assert watch.missing_warnings(s, KIT, CR, FOUND, NOW, tiktok_only) == []


def test_no_warning_when_other_platform_failed_to_load():
    s = state({"big-save": {"TikTok": NOW - 3600}})
    assert watch.missing_warnings(s, KIT, CR, {"TikTok": [("b", "t")], "YouTube": []}, NOW, OPEN) == []


def test_old_entries_expire():
    s = state({"big-save": {"TikTok": NOW - 7 * 3600}})
    assert watch.missing_warnings(s, KIT, CR, FOUND, NOW, OPEN) == []
    assert s["_live"] == {}
