#!/usr/bin/env python3
"""Official Zeus: God of Pride seasonal schedule collector.

Parses official update notice HTML tables on zeus.com2us.com/p/{uuid} and writes
./schedule.json (stdlib only, zero API keys required).

Tracks:
- 점령전 (Conquest War) rounds -> fixed Sunday 20:00 schedule + active dates
- 아카디아 제전 (Arcadia Festival) growth & challenge windows
  -> guild rule: challenge weeks ONLY (Elpis Sat 20:00 / Theon Sun 21:00)
- 공성전 (Siege War) dates when published in official update notices
- 콘텐츠 시즌 (Midas Vault / Colosseum / Hall of Trials) metadata

Fault-tolerant: merges with existing schedule.json so transient errors never wipe data.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
NEWS_PATH = ROOT_DIR / "news.json"
OUTPUT_PATH = ROOT_DIR / "schedule.json"

KST = dt.timezone(dt.timedelta(hours=9))
SEED_UPDATE_URLS = [
    "https://zeus.com2us.com/p/f1c76330-2b2c-443d-9aec-5ee375283450",  # 12/23(수) 업데이트 상세 안내
]
# Dates published only as an image (1월 콘텐츠 일정 캘린더), so they cannot be parsed.
# An update notice that covers the same round replaces the entry here.
# 점령전 uses the dashboard's fixed Sunday 20:00 rule; the calendar gives no times.
CALENDAR_URL = "https://zeus.com2us.com/p/745fb881-7b0f-4912-99f8-d3127a2a79fb"
CALENDAR_CONQUEST: list[dict[str, Any]] = [
    {"label": "점령전 시즌5 1차", "date": "2027-01-24", "time": "20:00", "raw": "1월 24일(일)", "sourceUrl": CALENDAR_URL},
    {"label": "점령전 시즌5 2차", "date": "2027-01-31", "time": "20:00", "raw": "1월 31일(일)", "sourceUrl": CALENDAR_URL},
]
CALENDAR_ARCADIA: list[dict[str, Any]] = [
    {
        "label": "1차 도전 기간",
        "kind": "challenge",
        "startDate": "2027-01-30",
        "startTime": "",
        "endDate": "2027-02-01",
        "endTime": "",
        "playDates": ["2027-01-30", "2027-01-31"],
        "raw": "1월 30일(토) ~ 1월 31일(일)",
        "sourceUrl": CALENDAR_URL,
    },
]
# 공성전·요새전: 같은 입찰로 갈리는 콘텐츠라 한 줄로 표시. 시각은 공식 규칙(일 20:00 전투 시작).
# 참가가 정해지면 tentative를 False로 바꾸고, 참가하지 않으면 항목을 지운다.
CALENDAR_SIEGE: list[dict[str, Any]] = [
    {"label": "공성전·요새전", "date": "2027-01-10", "time": "20:00", "guild": "테온", "tentative": True, "raw": "1월 10일(일)", "sourceUrl": CALENDAR_URL},
]
DATE_KOR_RE = re.compile(r"(?:(20\d{2})\s*년\s*)?(\d{1,2})\s*월\s*(\d{1,2})\s*일(?:\([월화수목금토일]\))?(?:\s*(\d{1,2}):(\d{2}))?")


def http_get(url: str, timeout: int = 12, retries: int = 2) -> str:
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (compatible; ZeusGuildDashboardBot/1.0)",
                    "Accept-Language": "ko-KR,ko;q=0.9",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(1.2 * (attempt + 1))
    assert last_err is not None
    raise last_err


def decode_next_html(page: str) -> str:
    return (
        page.replace("\\u003c", "<")
        .replace("\\u003e", ">")
        .replace("\\u0026", "&")
        .replace('\\"', '"')
        .replace("\\n", "\n")
    )


def infer_iso_date(year_str: str | None, month: int, day: int, ref_year: int, ref_month: int) -> str:
    if year_str:
        year = int(year_str)
    else:
        year = ref_year
        # Handle year boundary cleanly (e.g., Dec 2026 patch note mentioning Jan 2027)
        if ref_month >= 11 and month <= 2:
            year = ref_year + 1
        elif ref_month <= 2 and month >= 11:
            year = ref_year - 1
    return f"{year:04d}-{month:02d}-{day:02d}"


def extract_post_meta(decoded_page: str, url: str) -> dict[str, Any]:
    ogt = re.search(r'property="og:title"\s+content="([^"]*)"', decoded_page)
    if not ogt:
        ogt = re.search(r"<title[^>]*>(.*?)</title>", decoded_page, re.S)
    title = html.unescape(ogt.group(1)).strip() if ogt else ""
    title = re.sub(r"\s*\|\s*제우스:\s*오만의\s*신\s*$", "", title).strip()

    today_kst = dt.datetime.now(KST).strftime("%Y-%m-%d")
    pub_candidates = re.findall(
        r'"(?:publishedAt|datePublished|createdAt|regDate|postedAt)"\s*:\s*"(20\d{2}-\d{2}-\d{2})',
        decoded_page,
    )
    valid_dates = [d for d in pub_candidates if d <= today_kst]
    post_date = valid_dates[0] if valid_dates else today_kst
    return {"title": title, "date": post_date, "url": url}


def extract_tables(decoded_page: str) -> list[list[list[str]]]:
    tables: list[list[list[str]]] = []
    for tbl in re.findall(r"<table[\s\S]*?</table>", decoded_page):
        rows: list[list[str]] = []
        for tr in re.findall(r"<tr[\s\S]*?</tr>", tbl):
            cells = [
                re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", td))).strip()
                for td in re.findall(r"<t[dh][\s\S]*?</t[dh]>", tr)
            ]
            if any(cells):
                rows.append(cells)
        if rows:
            tables.append(rows)
    return tables


def expand_challenge_play_dates(start_iso: str, end_iso: str, end_hm: str) -> list[str]:
    """Return challenge dates covered by a window (excluding early-morning end day like 04:59 Mon)."""
    start_d = dt.date.fromisoformat(start_iso)
    end_d = dt.date.fromisoformat(end_iso)
    if end_hm and end_hm <= "06:00" and end_d > start_d:
        end_d = end_d - dt.timedelta(days=1)
    out: list[str] = []
    cur = start_d
    while cur <= end_d and len(out) < 14:
        out.append(cur.isoformat())
        cur += dt.timedelta(days=1)
    return out


def parse_update_tables(decoded_page: str, url: str) -> dict[str, Any]:
    meta = extract_post_meta(decoded_page, url)
    ref_year = int(meta["date"][:4])
    ref_month = int(meta["date"][5:7])
    tables = extract_tables(decoded_page)

    conquest: list[dict[str, Any]] = []
    arcadia_phases: list[dict[str, Any]] = []
    siege: list[dict[str, Any]] = []
    seasons: list[dict[str, str]] = []

    for rows in tables:
        flat_header = " ".join(" ".join(r) for r in rows[:2])

        # 1) 콘텐츠 시즌 표
        if "콘텐츠" in flat_header and "시즌" in flat_header:
            for r in rows:
                if len(r) >= 3 and any(k in r[0] for k in ("미다스의 금고", "콜로세움", "시련의 전당")):
                    seasons.append(
                        {
                            "name": r[0],
                            "season": r[1],
                            "period": r[2],
                            "duration": r[3] if len(r) >= 4 else "",
                        }
                    )
            continue

        # 2) 점령전 회차 표
        if "점령전" in flat_header and ("회차" in flat_header or "일시" in flat_header):
            for r in rows[1:]:
                if len(r) < 2:
                    continue
                label, when = r[0], r[1]
                m = DATE_KOR_RE.search(when)
                if not m:
                    continue
                iso_date = infer_iso_date(m.group(1), int(m.group(2)), int(m.group(3)), ref_year, ref_month)
                hh = int(m.group(4)) if m.group(4) is not None else 20
                mm = int(m.group(5)) if m.group(5) is not None else 0
                conquest.append(
                    {
                        "label": label,
                        "date": iso_date,
                        "time": f"{hh:02d}:{mm:02d}",
                        "raw": when,
                        "sourceUrl": url,
                    }
                )
            continue

        # 3) 아카디아 제전 회차 표
        if "아카디아 제전" in flat_header:
            for r in rows[1:]:
                if len(r) < 2:
                    continue
                label, when = r[0], r[1]
                parts = when.split("~")
                m_start = DATE_KOR_RE.search(parts[0]) if parts else None
                m_end = DATE_KOR_RE.search(parts[1]) if len(parts) > 1 else None
                if not m_start or not m_end:
                    continue
                start_date = infer_iso_date(m_start.group(1), int(m_start.group(2)), int(m_start.group(3)), ref_year, ref_month)
                end_date = infer_iso_date(m_end.group(1), int(m_end.group(2)), int(m_end.group(3)), ref_year, ref_month)
                start_hm = f"{int(m_start.group(4)):02d}:{int(m_start.group(5)):02d}" if m_start.group(4) else "05:00"
                end_hm = f"{int(m_end.group(4)):02d}:{int(m_end.group(5)):02d}" if m_end.group(4) else "04:59"
                kind = "challenge" if "도전" in label else ("growth" if "성장" in label else "other")
                play_dates = expand_challenge_play_dates(start_date, end_date, end_hm) if kind == "challenge" else []
                arcadia_phases.append(
                    {
                        "label": label,
                        "kind": kind,
                        "startDate": start_date,
                        "startTime": start_hm,
                        "endDate": end_date,
                        "endTime": end_hm,
                        "playDates": play_dates,
                        "raw": when,
                        "sourceUrl": url,
                    }
                )
            continue

        # 4) 공성전 회차 표 (향후 공지 자동 대응)
        if "공성전" in flat_header and ("회차" in flat_header or "일시" in flat_header or "일정" in flat_header):
            for r in rows[1:]:
                if len(r) < 2:
                    continue
                label, when = r[0], r[1]
                m = DATE_KOR_RE.search(when)
                if not m:
                    continue
                iso_date = infer_iso_date(m.group(1), int(m.group(2)), int(m.group(3)), ref_year, ref_month)
                hh = int(m.group(4)) if m.group(4) is not None else 20
                mm = int(m.group(5)) if m.group(5) is not None else 0
                siege.append(
                    {
                        "label": label,
                        "date": iso_date,
                        "time": f"{hh:02d}:{mm:02d}",
                        "raw": when,
                        "guild": "테온",
                        "tentative": True,
                        "sourceUrl": url,
                    }
                )

    return {
        "meta": meta,
        "conquest": conquest,
        "arcadia": arcadia_phases,
        "siege": siege,
        "seasons": seasons,
    }


def collect_candidate_update_urls() -> list[str]:
    urls: list[str] = list(SEED_UPDATE_URLS)
    seen = set(urls)
    if NEWS_PATH.exists():
        try:
            news = json.loads(NEWS_PATH.read_text(encoding="utf-8"))
            for item in news.get("official") or []:
                title = str(item.get("title") or "")
                url = str(item.get("url") or "").strip()
                if not url or url in seen or not url.startswith("https://zeus.com2us.com/p/"):
                    continue
                if "업데이트" in title and ("상세" in title or "안내" in title):
                    seen.add(url)
                    urls.append(url)
        except Exception as exc:
            print(f"[warn] Failed reading news.json: {exc}", file=sys.stderr)
    return urls


def load_existing() -> dict[str, Any]:
    if not OUTPUT_PATH.exists():
        return {}
    try:
        data = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        print(f"[warn] Failed reading existing schedule.json: {exc}", file=sys.stderr)
        return {}


def add_calendar_rounds(conquest: list[dict[str, Any]], arcadia: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fill rounds known only from the calendar image; parsed notices always win."""
    conquest = [c for c in conquest if c.get("sourceUrl") != CALENDAR_URL]
    arcadia = [a for a in arcadia if a.get("sourceUrl") != CALENDAR_URL]
    norm = lambda label: re.sub(r"\s+", "", str(label or ""))
    known_dates = {c["date"] for c in conquest}
    known_labels = {norm(c.get("label")) for c in conquest}
    last_notice_end = max((a["endDate"] for a in arcadia), default="")
    conquest += [
        dict(c) for c in CALENDAR_CONQUEST
        if c["date"] not in known_dates and norm(c["label"]) not in known_labels
    ]
    # A notice announces a whole 제전 season, so once one reaches this date the calendar is outdated
    arcadia += [dict(a) for a in CALENDAR_ARCADIA if a["startDate"] >= last_notice_end]
    return conquest, arcadia


def add_calendar_siege(siege: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fill siege dates known only from the calendar image; a notice for the same week wins."""
    siege = [s for s in siege if s.get("sourceUrl") != CALENDAR_URL]
    known = [dt.date.fromisoformat(s["date"]) for s in siege]
    for c in CALENDAR_SIEGE:
        day = dt.date.fromisoformat(c["date"])
        if not any(abs((day - k).days) < 7 for k in known):
            siege.append(dict(c))
    return siege


def main() -> int:
    now_kst = dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    existing = load_existing()
    candidates = collect_candidate_update_urls()

    conquest_by_key: dict[str, dict[str, Any]] = {}
    arcadia_by_key: dict[str, dict[str, Any]] = {}
    siege_by_key: dict[str, dict[str, Any]] = {}
    seasons_latest: list[dict[str, str]] = list(existing.get("seasons") or [])
    source_meta: dict[str, str] = dict(existing.get("source") or {})

    # Seed from existing schedule.json so transient network issues preserve prior schedules
    for c in existing.get("conquest") or []:
        if c.get("date"):
            conquest_by_key[f"{c['date']}|{c.get('label', '')}"] = c
    for a in existing.get("arcadia") or []:
        if a.get("startDate") and a.get("endDate"):
            arcadia_by_key[f"{a['startDate']}|{a['endDate']}|{a.get('kind', '')}"] = a
    for s in existing.get("siege") or []:
        if s.get("date"):
            siege_by_key[f"{s['date']}|{s.get('label', '')}"] = s

    fetched_ok = 0
    latest_source_date = str(source_meta.get("date") or "")

    for url in candidates:
        try:
            raw = http_get(url)
            decoded = decode_next_html(raw)
            parsed = parse_update_tables(decoded, url)
        except Exception as exc:
            print(f"[warn] Update post fetch failed ({url}): {exc}", file=sys.stderr)
            continue

        if not (parsed["conquest"] or parsed["arcadia"] or parsed["siege"] or parsed["seasons"]):
            continue
        fetched_ok += 1

        meta = parsed["meta"]
        if meta["date"] >= latest_source_date:
            latest_source_date = meta["date"]
            source_meta = meta
            if parsed["seasons"]:
                seasons_latest = parsed["seasons"]

        for c in parsed["conquest"]:
            conquest_by_key[f"{c['date']}|{c['label']}"] = c
        for a in parsed["arcadia"]:
            arcadia_by_key[f"{a['startDate']}|{a['endDate']}|{a['kind']}"] = a
        for s in parsed["siege"]:
            siege_by_key[f"{s['date']}|{s['label']}"] = s

    conquest_all, arcadia_all = add_calendar_rounds(list(conquest_by_key.values()), list(arcadia_by_key.values()))
    conquest_list = sorted(conquest_all, key=lambda x: (x["date"], x.get("time", "")))
    arcadia_list = sorted(arcadia_all, key=lambda x: (x["startDate"], x["endDate"]))
    siege_list = sorted(add_calendar_siege(list(siege_by_key.values())), key=lambda x: (x["date"], x.get("time", "")))

    # Guild-specific Arcadia rule requested by admin:
    # Only weeks with a challenge period -> Elpis Sat 20:00 / Theon Sun 21:00
    guild_arcadia_events: list[dict[str, str]] = []
    for ph in arcadia_list:
        if ph.get("kind") != "challenge":
            continue
        for pd in ph.get("playDates") or []:
            d = dt.date.fromisoformat(pd)
            if d.weekday() == 5:  # Saturday -> Elpis 20:00
                guild_arcadia_events.append(
                    {"date": pd, "guild": "엘피스", "time": "20:00", "label": ph["label"]}
                )
            elif d.weekday() == 6:  # Sunday -> Theon 21:00
                guild_arcadia_events.append(
                    {"date": pd, "guild": "테온", "time": "21:00", "label": ph["label"]}
                )
    guild_arcadia_events.sort(key=lambda x: (x["date"], x["guild"]))

    output = {
        "schemaVersion": 1,
        "updatedAt": now_kst,
        "schedule": "매일 09:00 KST 공식 업데이트 공지 자동 파싱",
        "source": source_meta,
        "rules": {
            "arcadia": {
                "엘피스": {"weekday": 6, "time": "20:00"},
                "테온": {"weekday": 0, "time": "21:00"},
            }
        },
        "conquest": conquest_list,
        "arcadia": arcadia_list,
        "arcadiaGuildEvents": guild_arcadia_events,
        "siege": siege_list,
        "seasons": seasons_latest,
    }
    OUTPUT_PATH.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"[ok] schedule.json written: sources_ok={fetched_ok}/{len(candidates)}, "
        f"conquest={len(conquest_list)}, arcadia={len(arcadia_list)} "
        f"(guild_events={len(guild_arcadia_events)}), siege={len(siege_list)}, seasons={len(seasons_latest)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
