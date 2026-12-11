# Desk Monitor

A black-and-white, responsive dashboard for your Mac. Runs locally with Python 3.10+ and no third-party packages, build step, or cloud service.

## Start

```sh
cd /Users/abhishekjaiswal/Projects/Monitoring
python3 server.py
```

Or double-click `start.command` in Finder. Keep the Terminal open. macOS may ask to allow incoming connections; allow them for access from other devices on your trusted network.

The server prints paired URLs for this Mac and your local network. Open the **Desk device** URL on your phone or tablet, or the **Kindle** URL in its browser. Both devices must be on the same network. Use the pairing key form if typing a shorter address is easier. The default pairing key is `jaiswal-abhi`. The key is stored in `.data/pairing-key`; treat the paired URL as private. Pairing persists via an HttpOnly cookie. To change the key and revoke existing device sessions, stop the server, replace the contents of `.data/pairing-key` with a different key, and restart. Deleting the file restores the default key.

`python3 server.py --host 127.0.0.1` restricts access to the Mac. `--port 9000` changes the port. Don't forward this port through your router: local HTTP traffic is unencrypted. Access stops while the Mac is asleep; the page reconnects after wake. Your Mac's IP can change; a DHCP reservation in your router keeps the URL stable.

## Views

- `/`: single-screen live dashboard: a 3 × 2 grid in landscape and a 2 × 3 grid in portrait, including phones. Cards and their contents scale to the available width and height without scrolling. Very small screens use smaller text to keep all six cards visible. Invert and desk-mode preferences are saved in each browser. Polls every three seconds; background tabs pause polling.
- `/eink`: server-rendered, JavaScript-free dashboard. A single-screen six-card table with viewport-sized text, white background, black text, manual refresh or 30-second, 1-minute, and 5-minute refresh. Kindle browser compatibility depends on model; start with manual refresh.
- Desk mode enlarges metrics and requests screen wake lock where supported. Wake lock generally requires HTTPS or localhost, so devices using a LAN HTTP URL may need their auto-lock settings adjusted.

## Collected metrics

CPU, physical memory (active + wired + compressed), swap, CPU-sorted processes, physical network interface traffic, battery, disk space, and uptime. macOS commands run read-only with timeouts. Unavailable metrics are shown explicitly; CPU/process/network data can be blocked inside restricted environments. Process CPU can exceed 100% across multiple cores. Battery state and slower system metrics refresh every 30 seconds.

Network rates are bytes/second, not ISP speed-test results. Traffic sums physical `en*` interfaces to avoid counting tunnel traffic twice. Totals are since server startup, not since midnight. An optional button runs a short Cloudflare HTTPS speed test (~10 MB download + 1 MB upload), limited to one start per minute. Nothing runs automatically. Results are rough throughput estimates including HTTPS overhead; latency is HTTPS request time rather than ICMP ping. The test contacts speed.cloudflare.com, which sees your public IP.

Codex reads only `token_count` usage metadata from local `~/.codex/sessions` JSONL files (or `$CODEX_HOME/sessions`). It scans at most 200 recent session files every 30 seconds, handles repeated cumulative token snapshots, and counts token deltas by local calendar date. Includes older sessions modified recently. Quotas show the last recorded snapshot and reset time; they are not live account queries. Cloud sessions, other devices, compressed logs, or other log formats may be absent. Token counts are not subscription billing or dollar estimates. No credentials or conversation contents are served to browsers.

SQLite history in `.data/history.sqlite3` stores CPU, memory percentage, and network rates every 15 seconds for seven days. The live charts show one hour; the authenticated history endpoint supports `?hours=24` or up to 168. No process names or conversation data are persisted in history. The server starts monitoring at launch.

## Optional startup after login

After testing, you can add `start.command` to System Settings → General → Login Items. It opens a Terminal window and starts monitoring after login. This project does not install a background service automatically.

## Checks

```sh
python3 -m unittest discover -s tests -v
node --check static/app.js
```

## Scope

Implemented: core resource monitoring, local Codex usage, one-hour charts with seven-day retained data, top processes, battery/disk notices, pairing, on-demand internet speed tests, responsive monochrome UI, and a no-JavaScript e-ink view.

Future additions: GPU/thermal sampling, authenticated live Codex quota integration, daily traffic accounting, configurable sustained alerts, card reordering, and richer history views.
