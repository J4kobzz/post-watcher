# post-watcher
Checks a TikTok and a YouTube channel every ~5 min and sends an ntfy push when a new post appears.
Config lives in repository secrets (`NTFY_TOPIC`, `WATCH_CONFIG`).

## How it works
- `watch.py` fetches the latest posts from each watched channel.
- New post IDs are compared against `seen.json`; anything unseen triggers an ntfy notification.
- A scheduled GitHub Actions workflow (`.github/`) runs the check and commits the updated `seen.json`.
