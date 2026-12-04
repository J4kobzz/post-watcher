# post-watcher

[![tests](https://github.com/J4kobzz/post-watcher/actions/workflows/tests.yml/badge.svg)](https://github.com/J4kobzz/post-watcher/actions/workflows/tests.yml)
[![post-watcher](https://github.com/J4kobzz/post-watcher/actions/workflows/watch.yml/badge.svg)](https://github.com/J4kobzz/post-watcher/actions/workflows/watch.yml)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
![license](https://img.shields.io/badge/license-MIT-green)

A serverless bot that watches a TikTok and a YouTube channel around the clock and sends a phone push
notification (via [ntfy](https://ntfy.sh)) within minutes of a new post going live. It matches posts to clip
campaigns, tells you exactly what to submit, and warns you if a clip was posted on one platform but forgotten
on the other.

It runs entirely on free GitHub Actions minutes: no server, no database, no paid APIs.

## Why

When you post clips for paid campaigns, each post has to be submitted within about 30 minutes, on both
platforms, with the right pinned comment. Doing that by hand means constantly refreshing two apps. This bot
does the watching and pings you only when you need to act.

## Features

- **Fast alerts:** checks both channels every ~3 minutes, 24/7, and pushes a notification with tap-to-open
  buttons for the post and the campaign page.
- **Campaign matching:** scores each post title against a keyword "kit" to pick the right campaign. The most
  specific match wins, so the TikTok and YouTube versions of one clip always land on the same entry.
- **Missing-platform warnings:** if a clip is live on TikTok but not YouTube (or the other way round) after
  20 minutes, you get a warning. It pairs posts by schedule time, so captions that differ between platforms
  don't cause false alarms.
- **Campaign-aware:** reads the campaign's live status from the Content Rewards API. A paused campaign gets a
  quiet note instead of an urgent push, and platforms a campaign doesn't pay on are never reported as missing.
- **No duplicate pings:** skips posts the desktop companion already auto-submitted.
- **Privacy by design:** account names and settings live only in encrypted repository secrets. The repo only
  ever stores SHA-256 hashes of post ids.
- **Resilient:** two independent sources for YouTube (yt-dlp and the RSS feed). Failed checks retry on the next
  loop, and unknown campaign states count as "open" so a real alert is never dropped.

## How it works

```mermaid
flowchart LR
    A[GitHub Actions<br/>every ~3 min] --> B[watch.py]
    B -->|yt-dlp| T[TikTok profile]
    B -->|yt-dlp + RSS| Y[YouTube Shorts]
    B --> M{new post?}
    M -->|match kit| C[Content Rewards API<br/>campaign status]
    C --> D{decision}
    D -->|submit| N[ntfy push 📱]
    D -->|paused| N
    D -->|views only / already submitted| S[skip]
    B --> P[pair check<br/>TikTok ↔ YouTube]
    P -->|missing after 20 min| N
    B --> J[(seen.json<br/>hashed ids)]
```

1. A scheduled workflow ([`.github/workflows/watch.yml`](.github/workflows/watch.yml)) runs `watch.py` in a
   loop for ~6 hours, then starts its own next run, so the watcher never stops.
2. `watch.py` loads the newest posts from each platform and compares their hashed ids against `seen.json`.
3. Each new post is matched to a campaign and classified (`submit`, `closed_notice`, `views_only`,
   `already_submitted`, `unmatched_closed`), and the right notification is sent.
4. The updated `seen.json` is committed back to the repo, which doubles as the bot's persistent memory.

The decision logic (matching, pairing, classification, parsing) is kept separate from the network code, so all
of it is unit-tested without secrets or network access.

## Setup

1. Fork this repo.
2. Install the [ntfy app](https://ntfy.sh) and subscribe to a hard-to-guess topic name.
3. Add two repository secrets (**Settings → Secrets and variables → Actions**):

   | Secret | Value |
   | --- | --- |
   | `NTFY_TOPIC` | your ntfy topic |
   | `WATCH_CONFIG` | JSON config, see below |

   ```json
   {
     "tiktok": "your_tiktok_handle",
     "youtube": "your_youtube_handle",
     "yt_channel": "UCxxxxxxxxxxxxxxxxxxxxxx",
     "campaign": "https://contentrewards.com/campaigns/<default-campaign-id>",
     "no_campaign": ["words that mark a views-only post"],
     "kit": {
       "streamer-any": { "match": ["streamer name"] },
       "clip-slug": {
         "match": ["distinctive", "words"],
         "campaign": "https://contentrewards.com/campaigns/<id>",
         "pinned_comment": "what to pin",
         "youtube_title": "Title used in warnings"
       }
     }
   }
   ```

4. Run the **post-watcher** workflow once from the Actions tab. The first run only records the existing posts;
   after that every new post triggers a push.

## Development

```bash
pip install -r requirements-dev.txt
ruff check .
pytest
```

Tests and lint run on every push via [`.github/workflows/tests.yml`](.github/workflows/tests.yml).

## Project layout

```
watch.py                    the watcher: pure logic + network helpers + main()
tests/test_watch.py         unit tests for matching, parsing, classification and pairing
seen.json                   bot state (hashed post ids, pairing history)
.github/workflows/
  watch.yml                 the 24/7 watcher loop
  tests.yml                 lint + tests CI
```

## License

[MIT](LICENSE)
