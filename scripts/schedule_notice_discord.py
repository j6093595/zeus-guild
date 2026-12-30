#!/usr/bin/env python3
"""Daily Discord guild content notice powered by official schedule.json.

Only announces seasonal contents (아카디아 제전 / 점령전 / 공성전) on dates when
they are officially scheduled, preventing false Saturday/Sunday notices during
Arcadia growth weeks.

Environment variables:
  DISCORD_SCHEDULE_WEBHOOK_URL  Optional dedicated webhook URL for notices.
  DISCORD_BOSS_WEBHOOK_URL      Fallback webhook URL (uses existing #보스알림 channel).
  DASHBOARD_URL                 Dashboard link included in the embed.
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

ROOT_DIR = Path(__file__).resolve().parent.parent
SCHEDULE_PATH = ROOT_DIR / "schedule.json"
KST = dt.timezone(dt.timedelta(hours=9))
DEFAULT_DASHBOARD_URL = "https://j6093595.github.io/zeus-guild/"
WEEKDAY_KO = ["월", "화", "수", "목", "금", "토", "일"]  # Python weekday: Mon=0 .. Sun=6
ALLOWED_WEBHOOK_PREFIXES = (
    "https://discord.com/api/webhooks/",
    "https://discordapp.com/api/webhooks/",
    "https://ptb.discord.com/api/webhooks/",
    "https://canary.discord.com/api/webhooks/",
)

# Regular weekly guild contents (seasonal contents come dynamically from schedule.json)
REGULAR_BY_PY_WEEKDAY: dict[int, list[dict[str, str]]] = {
    0: [  # 월요일
        {"guild": "엘피스", "time": "20:00", "title": "성물 방어전 → 길드레이드 (연계)"},
        {"guild": "공통", "time": "21:00", "title": "침공 보스"},
        {"guild": "테온", "time": "21:00", "title": "성물 방어전 (침공 이후)"},
    ],
    2: [  # 수요일
        {"guild": "테온", "time": "21:00", "title": "항아리 보스"},
    ],
    3: [  # 목요일
        {"guild": "공통", "time": "21:00", "title": "침공 보스"},
    ],
    4: [  # 금요일
        {"guild": "엘피스", "time": "20:30", "title": "항아리 보스"},
        {"guild": "테온", "time": "21:00", "title": "항아리 보스"},
    ],
    6: [  # 일요일
        {"guild": "테온", "time": "21:00", "title": "길드레이드"},
    ],
}


def load_schedule(path: Path = SCHEDULE_PATH) -> dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def short_ko_date(iso_date: str) -> str:
    d = dt.date.fromisoformat(iso_date)
    return f"{d.month}/{d.day}({WEEKDAY_KO[d.weekday()]})"


def battle_title(kind: str, entry: dict[str, Any]) -> str:
    label = str(entry.get("label") or "").strip()
    title = label if label.startswith(kind) else (f"{kind} ({label})" if label else kind)
    return f"{title} (참가 미정)" if entry.get("tentative") else title


def build_daily_items(target_date: dt.date, sched: dict[str, Any]) -> tuple[list[dict[str, str]], list[str]]:
    iso = target_date.isoformat()
    wd = target_date.weekday()
    items: list[dict[str, str]] = []
    notes: list[str] = []

    # 1) Regular items (Sun guild raid handled together with seasonal chaining below)
    for row in REGULAR_BY_PY_WEEKDAY.get(wd, []):
        if wd == 6 and row["guild"] == "테온" and row["title"] == "길드레이드":
            continue
        items.append(dict(row))

    # 2) Conquest War & 3) Arcadia Festival & 5) Sunday Theon guild raid
    conquest_today = [c for c in (sched.get("conquest") or []) if c.get("date") == iso]
    arcadia_today = [a for a in (sched.get("arcadiaGuildEvents") or []) if a.get("date") == iso]
    theon_arcadia_today = [a for a in arcadia_today if a.get("guild") == "테온"]
    other_arcadia_today = [a for a in arcadia_today if a.get("guild") != "테온"]

    # Non-Theon Arcadia (e.g., Elpis Saturday 20:00)
    for a in other_arcadia_today:
        items.append({"guild": a["guild"], "time": a["time"], "title": f"아카디아 제전 ({a.get('label', '도전 기간')})"})

    # 4) Siege / Fortress War: treated as the same content as Conquest War, so on Sunday
    #    Theon's round takes the 20:00 conquest slot in the chain below.
    battles_today = [("점령전", c) for c in conquest_today]
    for s in sched.get("siege") or []:
        if s.get("date") != iso:
            continue
        if wd == 6 and s.get("guild", "테온") == "테온":
            battles_today.append(("공성전", s))
        else:
            items.append({"guild": s.get("guild", "테온"), "time": s.get("time", "20:00"), "title": battle_title("공성전", s)})

    # Sunday Theon exact sequence:
    # - Conquest/Siege + Arcadia : 20:00 점령전 → 아카디아 제전 2회 → 길드레이드
    # - Conquest/Siege only      : 20:00 점령전 → 길드레이드
    # - Arcadia only       : 21:00 아카디아 제전 2회 → 길드레이드 → 레이드 분배
    # - Neither            : 21:00 길드레이드 → 레이드 분배
    if wd == 6:
        if battles_today:
            c_title = " → ".join(battle_title(kind, b) for kind, b in battles_today)
            c_time = battles_today[0][1].get("time", "20:00")
            if theon_arcadia_today:
                a_label = str(theon_arcadia_today[0].get("label") or "도전 기간").strip()
                items.append({
                    "guild": "테온",
                    "time": c_time,
                    "title": f"{c_title} → 아카디아 제전 2회 ({a_label}) → 길드레이드",
                })
            else:
                items.append({
                    "guild": "테온",
                    "time": c_time,
                    "title": f"{c_title} → 길드레이드",
                })
        elif theon_arcadia_today:
            a = theon_arcadia_today[0]
            a_label = str(a.get("label") or "도전 기간").strip()
            items.append({
                "guild": "테온",
                "time": a.get("time", "21:00"),
                "title": f"아카디아 제전 2회 ({a_label}) → 길드레이드 → 레이드 분배",
            })
        else:
            items.append({
                "guild": "테온",
                "time": "21:00",
                "title": "길드레이드 → 레이드 분배",
            })
    else:
        for c in conquest_today:
            items.append({"guild": "테온", "time": c.get("time", "20:00"), "title": battle_title("점령전", c)})
        for a in theon_arcadia_today:
            items.append({"guild": a["guild"], "time": a["time"], "title": f"아카디아 제전 ({a.get('label', '도전 기간')})"})

    # 6) Helpful growth-period note on Sat/Sun when there is NO Arcadia challenge today
    if wd in (5, 6) and not arcadia_today:
        growth_now = [
            p for p in (sched.get("arcadia") or [])
            if p.get("kind") == "growth" and p.get("startDate", "") <= iso < p.get("endDate", "")
        ]
        next_ch = [
            p for p in (sched.get("arcadia") or [])
            if p.get("kind") == "challenge" and p.get("startDate", "") > iso
        ]
        if growth_now or next_ch:
            next_txt = ""
            if next_ch:
                pds = next_ch[0].get("playDates") or []
                if pds:
                    next_txt = f" · 다음 도전: {', '.join(short_ko_date(d) for d in pds)}"
            phase_label = growth_now[0].get("label", "성장 기간") if growth_now else "휴식 기간"
            notes.append(f"오늘 **아카디아 제전 도전 없음** ({phase_label}{next_txt})")

    guild_order = {"엘피스": 0, "공통": 1, "테온": 2}
    items.sort(key=lambda x: (x["time"], guild_order.get(x["guild"], 9)))
    return items, notes


def build_payload(target_date: dt.date, sched: dict[str, Any], dashboard_url: str) -> dict[str, Any] | None:
    items, notes = build_daily_items(target_date, sched)
    if not items and not notes:
        return None

    date_str = short_ko_date(target_date.isoformat())
    lines = [f"• **[{it['guild']}] {it['time']}** — {it['title']}" for it in items]
    desc = "\n".join(lines) if lines else "오늘은 정기 길드 콘텐츠가 없습니다."
    if notes:
        desc += "\n\nℹ️ " + "\nℹ️ ".join(notes)
    desc += f"\n\n[📅 대시보드 일정표 · 불참신청 보기]({dashboard_url})"

    src = sched.get("source") or {}
    footer_txt = f"테온 & 엘피스 · 공식 일정 연동 ({src.get('title', 'schedule.json')})"
    return {
        "username": "제우스 길드 일정 알리미",
        "content": f"📅 **{date_str} 길드 콘텐츠 안내**",
        "embeds": [
            {
                "title": f"오늘의 길드 일정 ({date_str})",
                "description": desc,
                "color": 0xD4AF37,
                "footer": {"text": footer_txt},
                "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
            }
        ],
    }


def post_webhook(webhook_url: str, payload: dict[str, Any]) -> None:
    req = urllib.request.Request(
        webhook_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "ZeusGuildScheduleNotice/1.0"},
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"Discord webhook returned HTTP {resp.status}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Send daily Zeus guild schedule notice to Discord.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--date", default="", help="Override KST date (YYYY-MM-DD) for testing.")
    args = parser.parse_args()

    target_date = (
        dt.date.fromisoformat(args.date)
        if args.date
        else dt.datetime.now(KST).date()
    )
    sched = load_schedule()
    dashboard_url = os.environ.get("DASHBOARD_URL", DEFAULT_DASHBOARD_URL).strip() or DEFAULT_DASHBOARD_URL
    payload = build_payload(target_date, sched, dashboard_url)

    if payload is None:
        print(f"[ok] No guild content or notice for {target_date.isoformat()} — skipping.")
        return 0

    if args.dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    webhook_url = (
        os.environ.get("DISCORD_SCHEDULE_WEBHOOK_URL", "").strip()
        or os.environ.get("DISCORD_BOSS_WEBHOOK_URL", "").strip()
    )
    if not webhook_url:
        print("[skip] No Discord webhook secret configured.")
        return 0
    if not any(webhook_url.startswith(p) for p in ALLOWED_WEBHOOK_PREFIXES):
        print("[error] Invalid Discord webhook URL.", file=sys.stderr)
        return 1

    post_webhook(webhook_url, payload)
    print(f"[ok] Sent daily schedule notice for {target_date.isoformat()}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
