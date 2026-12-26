#!/usr/bin/env python3
"""Pre-start Discord alerts (1 hour before & 5 minutes before) for Zeus guild contents.

Reads ./schedule.json and regular weekly rules via schedule_notice_discord.py so
seasonal contents (아카디아 제전 / 점령전 / 공성전) only trigger alarms on dates when
they are officially scheduled.

Environment variables:
  DISCORD_SCHEDULE_WEBHOOK_URL  Preferred webhook URL for #콘텐츠알림.
  DISCORD_BOSS_WEBHOOK_URL      Fallback webhook URL if schedule webhook is unset.
  SCHEDULE_ALERT_STATE_PATH     JSON dedupe state path (default: .schedule_alert_state.json).
  SCHEDULE_ALERT_MENTION        Optional mention string (default: empty).
  SCHEDULE_ALERT_TTS            Optional TTS flag (default: "0").
  SCHEDULE_ALERT_EXACT_WAIT     "1" to wait until exact target minute (default: "0").
  SCHEDULE_ALERT_EARLY_MIN      Catch alerts up to N minutes before target (default: 6).
  SCHEDULE_ALERT_LATE_MIN       Catch alerts up to N minutes after target (default: 3).
  DASHBOARD_URL                 Dashboard link included in embed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from schedule_notice_discord import (
    ALLOWED_WEBHOOK_PREFIXES,
    DEFAULT_DASHBOARD_URL,
    KST,
    build_daily_items,
    load_schedule,
    post_webhook,
    short_ko_date,
)

DEFAULT_STATE_PATH = Path(".schedule_alert_state.json")
LEAD_MINUTES = (60, 5)
MAX_SINGLE_WAIT_SEC = 390
MAX_TOTAL_WAIT_SEC = 480


def load_sent_keys(path: Path, now_ms: int) -> dict[str, int]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            cutoff = now_ms - 48 * 3600_000
            return {
                str(k): int(v)
                for k, v in raw.items()
                if isinstance(v, (int, float)) and int(v) > cutoff
            }
    except Exception as exc:
        print(f"[warn] Failed to read state file {path}: {exc}", file=sys.stderr)
    return {}


def save_sent_keys(path: Path, sent: dict[str, int]) -> None:
    path.write_text(json.dumps(sent, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def collect_scheduled_slots(now_kst: dt.datetime, sched: dict[str, Any]) -> list[dict[str, Any]]:
    """Group guild content items by exact KST start datetime (today and tomorrow)."""
    slots: dict[str, dict[str, Any]] = {}
    base_date = now_kst.date()
    for offset_days in (0, 1):
        target_date = base_date + dt.timedelta(days=offset_days)
        iso_date = target_date.isoformat()
        items, _notes = build_daily_items(target_date, sched)
        for it in items:
            hm = str(it.get("time") or "").strip()
            parts = hm.split(":")
            if len(parts) != 2 or not all(p.isdigit() for p in parts):
                continue
            hh, mm = int(parts[0]), int(parts[1])
            if not (0 <= hh <= 23 and 0 <= mm <= 59):
                continue
            start_dt = dt.datetime(target_date.year, target_date.month, target_date.day, hh, mm, tzinfo=KST)
            slot_key = f"{iso_date}_{hh:02d}:{mm:02d}"
            slot = slots.setdefault(
                slot_key,
                {
                    "slotKey": slot_key,
                    "date": iso_date,
                    "time": f"{hh:02d}:{mm:02d}",
                    "startDt": start_dt,
                    "items": [],
                },
            )
            slot["items"].append(it)
    return sorted(slots.values(), key=lambda s: s["startDt"])


def find_due_alerts(
    now_kst: dt.datetime,
    sched: dict[str, Any],
    sent_keys: dict[str, int],
    early_min: int = 6,
    late_min: int = 3,
) -> list[dict[str, Any]]:
    now_ms = int(now_kst.timestamp() * 1000)
    early_ms = max(0, early_min) * 60_000
    late_ms = max(0, late_min) * 60_000
    alerts: list[dict[str, Any]] = []

    for slot in collect_scheduled_slots(now_kst, sched):
        start_ms = int(slot["startDt"].timestamp() * 1000)
        for lead_min in LEAD_MINUTES:
            target_ms = start_ms - (lead_min * 60_000)
            diff_ms = target_ms - now_ms  # >0: upcoming, <0: slightly past target (cron jitter)
            if not (-late_ms <= diff_ms <= early_ms):
                continue
            key = f"{slot['slotKey']}_lead{lead_min}"
            if key in sent_keys:
                continue
            alerts.append(
                {
                    "key": key,
                    "date": slot["date"],
                    "time": slot["time"],
                    "leadMin": lead_min,
                    "targetMs": target_ms,
                    "startMs": start_ms,
                    "items": slot["items"],
                }
            )

    alerts.sort(key=lambda a: (a["targetMs"], -a["leadMin"]))
    return alerts


def format_lead_label(lead_min: int) -> tuple[str, str, int]:
    if lead_min >= 60 and lead_min % 60 == 0:
        hrs = lead_min // 60
        return (f"{hrs}시간 전", f"{hrs}시간 뒤", 0x38BDF8)
    return (f"{lead_min}분 전", f"{lead_min}분 뒤", 0xF97316)


def build_alert_payload(
    alert: dict[str, Any],
    mention: str,
    dashboard_url: str,
    tts: bool = False,
) -> dict[str, Any]:
    short_tag, long_tag, color = format_lead_label(alert["leadMin"])
    items = alert["items"]
    first = items[0]
    first_summary = f"[{first['guild']}] {first['title']}"
    if len(items) > 1:
        summary = f"{first_summary} 외 {len(items) - 1}건"
    else:
        summary = first_summary

    icon = "⏰" if alert["leadMin"] >= 60 else "🔔"
    alert_line = f"{icon} **{short_tag} ({alert['time']})** — {summary}"
    content = f"{mention} {alert_line}" if mention else alert_line

    date_str = short_ko_date(alert["date"])
    lines = [f"• **[{it['guild']}] {it['time']}** — {it['title']}" for it in items]
    desc = "\n".join(lines) + f"\n\n[📅 대시보드 일정표 · 불참신청 보기]({dashboard_url})"

    return {
        "username": "제우스 길드 일정 알리미",
        "content": content,
        "tts": bool(tts),
        "embeds": [
            {
                "title": f"{icon} {long_tag} 콘텐츠 시작! ({date_str} {alert['time']})",
                "description": desc,
                "color": color,
                "footer": {"text": "테온 & 엘피스 · 공식 일정 연동 (1시간 전 / 5분 전 알림)"},
                "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
            }
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Send 1h and 5m pre-start guild content alerts to Discord.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--now", default="", help="Override current KST ISO datetime for testing.")
    parser.add_argument("--early-min", type=int, default=int(os.environ.get("SCHEDULE_ALERT_EARLY_MIN", "6")))
    parser.add_argument("--late-min", type=int, default=int(os.environ.get("SCHEDULE_ALERT_LATE_MIN", "3")))
    parser.add_argument(
        "--exact-wait",
        action="store_true",
        default=os.environ.get("SCHEDULE_ALERT_EXACT_WAIT", "0") == "1",
        help="Wait until exact target minute before sending.",
    )
    args = parser.parse_args()

    webhook_url = (
        os.environ.get("DISCORD_SCHEDULE_WEBHOOK_URL", "").strip()
        or os.environ.get("DISCORD_BOSS_WEBHOOK_URL", "").strip()
    )
    if not args.dry_run:
        if not webhook_url:
            print("[skip] No Discord webhook secret configured.")
            return 0
        if not any(webhook_url.startswith(p) for p in ALLOWED_WEBHOOK_PREFIXES):
            print("[error] Invalid Discord webhook URL.", file=sys.stderr)
            return 1

    if args.now:
        parsed_now = dt.datetime.fromisoformat(args.now)
        now_kst = parsed_now.replace(tzinfo=KST) if parsed_now.tzinfo is None else parsed_now.astimezone(KST)
    else:
        now_kst = dt.datetime.now(KST)

    state_path = Path(os.environ.get("SCHEDULE_ALERT_STATE_PATH", str(DEFAULT_STATE_PATH)))
    mention = os.environ.get("SCHEDULE_ALERT_MENTION", "").strip()
    tts_enabled = os.environ.get("SCHEDULE_ALERT_TTS", "0").strip() == "1"
    dashboard_url = os.environ.get("DASHBOARD_URL", DEFAULT_DASHBOARD_URL).strip() or DEFAULT_DASHBOARD_URL

    now_ms = int(now_kst.timestamp() * 1000)
    sent_keys = load_sent_keys(state_path, now_ms)
    sched = load_schedule()
    due_alerts = find_due_alerts(now_kst, sched, sent_keys, early_min=args.early_min, late_min=args.late_min)

    if not due_alerts:
        upcoming = [
            s for s in collect_scheduled_slots(now_kst, sched)
            if int(s["startDt"].timestamp() * 1000) > now_ms
        ]
        if upcoming:
            nxt = upcoming[0]
            rem_min = round((int(nxt["startDt"].timestamp() * 1000) - now_ms) / 60_000)
            print(f"[ok] No content alert due at {now_kst.strftime('%Y-%m-%d %H:%M KST')}. Next: {nxt['date']} {nxt['time']} in {rem_min}m")
        else:
            print(f"[ok] No content alert due at {now_kst.strftime('%Y-%m-%d %H:%M KST')}.")
        if not args.dry_run:
            save_sent_keys(state_path, sent_keys)
        return 0

    if args.dry_run:
        payloads = [build_alert_payload(a, mention, dashboard_url, tts=tts_enabled) for a in due_alerts]
        print(json.dumps(payloads, ensure_ascii=False, indent=2))
        return 0

    max_single_wait = float(os.environ.get("SCHEDULE_ALERT_MAX_SINGLE_WAIT_SEC", str(MAX_SINGLE_WAIT_SEC)))
    max_total_wait = float(os.environ.get("SCHEDULE_ALERT_MAX_TOTAL_WAIT_SEC", str(MAX_TOTAL_WAIT_SEC)))
    waited_total = 0.0
    sent_count = 0
    try:
        for alert in due_alerts:
            if args.exact_wait:
                cur_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
                wait_sec = (alert["targetMs"] - cur_ms) / 1000.0
                if wait_sec > max_single_wait or (waited_total + max(0.0, wait_sec)) > max_total_wait:
                    print(f"[defer] {alert['key']} wait {wait_sec:.0f}s exceeds budget; next cron will handle it.")
                    continue
                if wait_sec > 1.0:
                    print(f"[wait] Sleeping {wait_sec:.1f}s until exact reminder time for {alert['key']}")
                    time.sleep(wait_sec)
                    waited_total += wait_sec

            payload = build_alert_payload(alert, mention, dashboard_url, tts=tts_enabled)
            post_webhook(webhook_url, payload)
            sent_keys[alert["key"]] = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
            sent_count += 1
            print(f"[ok] Sent content alert {alert['key']}.")
    finally:
        save_sent_keys(state_path, sent_keys)

    print(f"[ok] Completed content alerts: sent={sent_count}/{len(due_alerts)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
