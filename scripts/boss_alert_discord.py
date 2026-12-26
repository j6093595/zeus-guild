#!/usr/bin/env python3
"""Read Firestore bossTimers and send pre-spawn alerts to a Discord Webhook.

Environment variables:
  DISCORD_BOSS_WEBHOOK_URL  Required (unless --dry-run). Must be a Discord webhook URL.
  BOSS_ALERT_WINDOW_MIN     Alert window before spawn in minutes (default: 10 for cron jitter).
  BOSS_ALERT_STATE_PATH     Path to JSON dedupe state file (default: .boss_alert_state.json).
  BOSS_ALERT_MENTION        Optional Discord mention text (e.g. "@everyone" or "<@&ROLE_ID>").
  DASHBOARD_URL             Optional link included in the embed (default: GitHub Pages URL).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any

KST = dt.timezone(dt.timedelta(hours=9))
FIRESTORE_URL = (
    "https://firestore.googleapis.com/v1/projects/zeus-guild-cdd85/"
    "databases/(default)/documents/zeus_guild/community_state"
)
DEFAULT_DASHBOARD_URL = "https://j6093595.github.io/zeus-guild/"
DEFAULT_STATE_PATH = Path(".boss_alert_state.json")
ALLOWED_WEBHOOK_PREFIXES = (
    "https://discord.com/api/webhooks/",
    "https://discordapp.com/api/webhooks/",
    "https://ptb.discord.com/api/webhooks/",
    "https://canary.discord.com/api/webhooks/",
)


def is_valid_webhook_url(url: str) -> bool:
    return bool(url) and any(url.startswith(p) for p in ALLOWED_WEBHOOK_PREFIXES)


def fetch_boss_timers() -> list[dict[str, Any]]:
    req = urllib.request.Request(
        FIRESTORE_URL,
        headers={"Accept": "application/json", "User-Agent": "ZeusGuildBossAlert/1.0"},
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    payload_str = data.get("fields", {}).get("payload", {}).get("stringValue", "")
    if not payload_str:
        return []
    parsed = json.loads(payload_str)
    bosses = parsed.get("bossTimers", [])
    return bosses if isinstance(bosses, list) else []


def get_rolled_next_spawn_ms(boss: dict[str, Any], now_ms: int) -> int:
    respawn_min = max(10, int(boss.get("respawnMin") or 480))
    respawn_ms = respawn_min * 60_000
    last_cut_at = int(boss.get("lastCutAt") or 0)
    if last_cut_at <= 0:
        return 0
    next_at = last_cut_at + respawn_ms
    # Same rollover policy as dashboard index.html (30m grace window)
    if next_at < now_ms - (30 * 60_000):
        cycles = ((now_ms - next_at) // respawn_ms) + 1
        next_at += cycles * respawn_ms
    return next_at


def format_kst_hm(ts_ms: int) -> str:
    return dt.datetime.fromtimestamp(ts_ms / 1000, tz=KST).strftime("%H:%M")


def load_sent_keys(path: Path, now_ms: int) -> dict[str, int]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            cutoff = now_ms - 24 * 3600_000
            return {str(k): int(v) for k, v in raw.items() if isinstance(v, (int, float)) and int(v) > cutoff}
    except Exception as exc:
        print(f"[warn] Failed to read state file {path}: {exc}", file=sys.stderr)
    return {}


def save_sent_keys(path: Path, sent: dict[str, int]) -> None:
    path.write_text(json.dumps(sent, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def find_upcoming_bosses(
    bosses: list[dict[str, Any]],
    now_ms: int,
    window_min: int,
    sent_keys: dict[str, int],
) -> list[dict[str, Any]]:
    window_ms = max(1, window_min) * 60_000
    alerts: list[dict[str, Any]] = []
    for b in bosses:
        if not isinstance(b, dict):
            continue
        name = str(b.get("name") or "").strip()
        if not name:
            continue
        next_at = get_rolled_next_spawn_ms(b, now_ms)
        if next_at <= 0:
            continue
        rem_ms = next_at - now_ms
        if not (0 < rem_ms <= window_ms):
            continue
        bid = str(b.get("id") or name)
        key = f"{bid}_{next_at}"
        if key in sent_keys:
            continue
        alerts.append(
            {
                "key": key,
                "name": name,
                "level": int(b.get("level") or 0),
                "zone": str(b.get("zone") or "").strip(),
                "respawnMin": max(10, int(b.get("respawnMin") or 480)),
                "nextSpawnAt": next_at,
                "remainMin": max(1, round(rem_ms / 60_000)),
                "spawnTimeKst": format_kst_hm(next_at),
            }
        )
    alerts.sort(key=lambda x: x["nextSpawnAt"])
    return alerts


def build_discord_payload(alerts: list[dict[str, Any]], mention: str, dashboard_url: str) -> dict[str, Any]:
    fields = []
    for a in alerts:
        lv = f"Lv.{a['level']} " if a["level"] > 0 else ""
        cycle_h = a["respawnMin"] // 60
        zone_txt = a["zone"] or "위치 미지정"
        fields.append(
            {
                "name": f"🔥 {lv}{a['name']} ({cycle_h}시간 젠)",
                "value": f"출현 예정: **{a['spawnTimeKst']}** (약 **{a['remainMin']}분 후**)\n위치: {zone_txt}",
                "inline": False,
            }
        )
    title = (
        f"⏱️ [보스 출현 임박] {alerts[0]['name']} 등 {len(alerts)}종"
        if len(alerts) > 1
        else f"⏱️ [보스 출현 임박] {alerts[0]['name']}"
    )
    payload: dict[str, Any] = {
        "username": "제우스 길드 보스 알리미",
        "embeds": [
            {
                "title": title,
                "description": f"곧 필드 보스가 출현합니다! 준비해 주세요.\n[📊 대시보드 보스 타이머 보기]({dashboard_url})",
                "color": 0xF59E0B,
                "fields": fields,
                "footer": {"text": "테온 & 엘피스 · Firestore 실시간 연동"},
                "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
            }
        ],
    }
    if mention:
        payload["content"] = mention
    return payload


def post_discord_webhook(webhook_url: str, payload: dict[str, Any]) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "ZeusGuildBossAlert/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"Discord webhook returned HTTP {resp.status}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Send Zeus guild boss pre-spawn alerts to Discord.")
    parser.add_argument("--dry-run", action="store_true", help="Print alert payload without posting to Discord.")
    parser.add_argument("--window-min", type=int, default=int(os.environ.get("BOSS_ALERT_WINDOW_MIN", "10")))
    args = parser.parse_args()

    webhook_url = os.environ.get("DISCORD_BOSS_WEBHOOK_URL", "").strip()
    if not args.dry_run:
        if not webhook_url:
            print("[skip] DISCORD_BOSS_WEBHOOK_URL secret is not configured yet.")
            return 0
        if not is_valid_webhook_url(webhook_url):
            print("[error] DISCORD_BOSS_WEBHOOK_URL does not look like a valid Discord webhook URL.", file=sys.stderr)
            return 1

    state_path = Path(os.environ.get("BOSS_ALERT_STATE_PATH", str(DEFAULT_STATE_PATH)))
    mention = os.environ.get("BOSS_ALERT_MENTION", "").strip()
    dashboard_url = os.environ.get("DASHBOARD_URL", DEFAULT_DASHBOARD_URL).strip() or DEFAULT_DASHBOARD_URL

    now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    sent_keys = load_sent_keys(state_path, now_ms)
    bosses = fetch_boss_timers()
    alerts = find_upcoming_bosses(bosses, now_ms, args.window_min, sent_keys)

    if not alerts:
        nearest = None
        for b in bosses:
            nxt = get_rolled_next_spawn_ms(b, now_ms)
            if nxt > now_ms:
                rem = round((nxt - now_ms) / 60_000)
                if nearest is None or rem < nearest[1]:
                    nearest = (b.get("name", "?"), rem, format_kst_hm(nxt))
        if nearest:
            print(f"[ok] No boss within {args.window_min}m. Nearest: {nearest[0]} in {nearest[1]}m ({nearest[2]} KST)")
        else:
            print(f"[ok] No boss within {args.window_min}m.")
        save_sent_keys(state_path, sent_keys)
        return 0

    payload = build_discord_payload(alerts, mention, dashboard_url)
    if args.dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    post_discord_webhook(webhook_url, payload)
    for a in alerts:
        sent_keys[a["key"]] = now_ms
    save_sent_keys(state_path, sent_keys)
    print(f"[ok] Sent Discord alert for {len(alerts)} boss(es): " + ", ".join(a["name"] for a in alerts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
