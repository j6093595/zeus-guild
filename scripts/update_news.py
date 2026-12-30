#!/usr/bin/env python3
"""Daily news & YouTube guide collector for the Zeus guild dashboard.

Outputs ./news.json using only Python standard library modules:
1. Official site: ongoing events (sitemap.xml + event roundup post), plus update
   notices and announcements found by walking each board's nearbyPosts links
   (the sitemap never lists those two boards)
2. YouTube channel Atom RSS feeds (no API key needed)
3. Optional YouTube Data API v3 search when YOUTUBE_API_KEY env var is set

Fault-tolerant: merges with existing news.json so transient network errors or
YouTube 503 throttling never wipe out previously collected items.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_PATH = ROOT_DIR / "news.json"

KST = dt.timezone(dt.timedelta(hours=9))
SITEMAP_URL = "https://zeus.com2us.com/sitemap.xml"
ROUNDUP_URL = "https://zeus.com2us.com/p/53bbb2f9-0379-436c-a67f-191ea9a1979c"

MAX_OFFICIAL_ITEMS = 12
MAX_YOUTUBE_ITEMS = 16
MAX_AUTO_PER_CHANNEL = 3
MAX_SITEMAP_POST_FETCH = 24
MAX_BOARD_HOPS = 60
MAX_BOARD_CURSORS = 5
MAX_UPDATE_ITEMS = 2
MAX_NOTICE_ITEMS = 3
MAX_NOTICE_AGE_DAYS = 14

# Starting posts for each board, used until news.json holds newer cursors
BOARD_SEEDS: dict[str, list[str]] = {
    "update": [
        "d464c46f-5202-4702-9c5f-044e4ff54b91",  # 12/30(수) 업데이트 상세 안내
        "f1c76330-2b2c-443d-9aec-5ee375283450",  # 12/23(수) 업데이트 상세 안내
    ],
    "notice": [
        "745fb881-7b0f-4912-99f8-d3127a2a79fb",  # 1월 콘텐츠 일정 캘린더 공개
        "b8110f9e-bda8-40f2-9d1d-3566a11e2e3a",  # 12/30(수) 신규 상품 안내
    ],
}
NOTICE_KEYWORDS = ("일정", "캘린더", "쿠폰", "상품", "패키지", "서버 이전", "이벤트", "라이브", "방송", "사전 안내", "보상")
NOTICE_SKIP_KEYWORDS = ("운영정책", "조치", "점검 안내")

# Verified channel IDs for Zeus: God of Pride creators (RSS requires zero API key)
YOUTUBE_CHANNELS: list[dict[str, Any]] = [
    {"id": "UCm9icYWvuMDJAEBg7_69jqA", "name": "제우스: 오만의 신", "official": True},
    {"id": "UCSTuWSKBNOqLHr7JsJ7smLw", "name": "맛나는꼬꼬", "official": False},
    {"id": "UCsmqtJOalPx4k7NcyDYS3Dw", "name": "오평리", "official": False},
]

ZEUS_KEYWORDS = (
    "제우스",
    "오만의 신",
    "오만의신",
    "zeus",
    "실타래",
    "서사시",
    "그래플러",
    "아르콘",
    "점령전",
    "아카디아",
    "콜로세움",
    "공성전",
    "시련의 전당",
)

YOUTUBE_NOISE_KEYWORDS = (
    "소통방송",
    "광고방송",
    "술 한잔",
    "짧방",
    "배아픔",
    "안 잘렸음",
    "시끌시끌",
)

SEED_OFFICIAL_NEWS: list[dict[str, Any]] = [
    {
        "id": "off-1223-update",
        "tag": "업데이트",
        "date": "2026-12-23",
        "dateLabel": "12/23(수)",
        "title": "12/23(수) 업데이트 상세 안내 (서사시 신규 악장·점령전 시즌4·제전 시즌4·콜로세움 시즌5)",
        "url": "https://zeus.com2us.com/p/f1c76330-2b2c-443d-9aec-5ee375283450",
        "pinned": True,
    },
    {
        "id": "off-xmas-comment",
        "tag": "이벤트",
        "date": "2026-12-23",
        "dateLabel": "~12/29 23:59",
        "title": "제우스에도 크리스마스가 왔어요! 댓글 이벤트 (~12/29 23:59)",
        "url": "https://zeus.com2us.com/p/6ee91847-9394-4b92-a97f-12a3810b6219",
    },
    {
        "id": "off-100day-events",
        "tag": "만료 주의",
        "date": "2026-12-23",
        "dateLabel": "~12/30 05:00",
        "title": "100일 기념 이벤트 5종 — 기간제 소환권 만료 주의 (~12/30 05:00)",
        "url": "https://zeus.com2us.com/p/adc17255-9ea4-4694-a155-a465d40b8020",
    },
    {
        "id": "off-santa-hat",
        "tag": "교환소",
        "date": "2026-12-23",
        "dateLabel": "~1/6 05:00",
        "title": "성탄의 물결! 산타 모자 교환소 (~1/6 05:00)",
        "url": "https://zeus.com2us.com/p/c867fb13-30cd-4f40-8196-1a6b9ff7d545",
    },
    {
        "id": "off-hermes-quest",
        "tag": "임무",
        "date": "2026-12-23",
        "dateLabel": "~1/6 05:00",
        "title": "산타걸 헤르메스의 임무 (~1/6 05:00)",
        "url": "https://zeus.com2us.com/p/cdb831ce-c388-442f-9f83-6c2768b19146",
    },
    {
        "id": "off-play-points",
        "tag": "해피아워",
        "date": "2026-12-22",
        "dateLabel": "12/24~12/26",
        "title": "Google Play Points 윈터랜드 해피아워 (12/24~12/26 15:00~24:00 최대 5배)",
        "url": "https://zeus.com2us.com/p/9e692699-6b5c-45ee-9817-b5dc864ec764",
    },
    {
        "id": "off-xmas-pkg",
        "tag": "패키지",
        "date": "2026-12-24",
        "dateLabel": "12/24(목)",
        "title": "12/24(목) 크리스마스 축제 패키지Ⅰ·Ⅱ 안내",
        "url": "https://zeus.com2us.com/p/42b772d6-b7e1-49b9-8e6f-abd755e6302d",
    },
]

SEED_YOUTUBE_GUIDES: list[dict[str, Any]] = [
    {
        "videoId": "0MjF2zAz9X8",
        "category": "업데이트",
        "date": "2026-12-23",
        "title": "12/23 업데이트 무과금 필수 5가지 핵심 공략",
        "channel": "서거북TV",
        "curated": True,
    },
    {
        "videoId": "5D6a_Y4_9cs",
        "category": "업데이트",
        "date": "2026-12-15",
        "title": "첫 번째 신규 클래스 [그래플러] 공식 티저 (2027.01.20)",
        "channel": "제우스: 오만의 신",
        "curated": True,
    },
    {
        "videoId": "xDVME_cK804",
        "category": "업데이트",
        "date": "2026-12-15",
        "title": "개발자 라이브 방송 · 점령전 시즌4 · 서사시 총정리",
        "channel": "직겜티비",
        "curated": True,
    },
    {
        "videoId": "j6VIC7Ud2rA",
        "category": "스펙업·서사시",
        "date": "2026-12-02",
        "title": "안 보면 후회하는 신규 아이템 컬렉션 · 업데이트 총정리",
        "channel": "맛나는꼬꼬",
        "curated": True,
    },
    {
        "videoId": "AEdYybb8Iy8",
        "category": "스펙업·서사시",
        "date": "2026-11-25",
        "title": "안 보면 후회하는 신규 교단 공략법 · 업데이트 총정리",
        "channel": "맛나는꼬꼬",
        "curated": True,
    },
    {
        "videoId": "qq8WJouRfpI",
        "category": "스펙업·서사시",
        "date": "2026-11-18",
        "title": "남들보다 전투력 빠르게 올리는 방법 · 서사시 스펙업 총정리",
        "channel": "맛나는꼬꼬",
        "curated": True,
    },
    {
        "videoId": "NJkzO5g6Wus",
        "category": "직업·초보",
        "date": "2026-11-14",
        "title": "초보자 · 복귀유저 핵심 꿀팁 10가지 & 직업 추천 TOP 3",
        "channel": "맛나는꼬꼬",
        "curated": True,
    },
    {
        "videoId": "taKAjxMXBhA",
        "category": "재화·공략",
        "date": "2026-11-01",
        "title": "실타래 분해 · 가성비 수급 핵심 공략",
        "channel": "오평리",
        "curated": True,
    },
]

SKIP_TITLE_SNIPPETS = ("이벤트 모아보기",)
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
POST_UUID_RE = re.compile(r"/p/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")
ISO_DATE_RE = re.compile(r"(20\d{2})[-./](\d{1,2})[-./](\d{1,2})")


def http_get(url: str, headers: dict[str, str] | None = None, timeout: int = 12, retries: int = 2) -> str:
    base_headers = {
        "User-Agent": "Mozilla/5.0 (compatible; ZeusGuildDashboardBot/1.0)",
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.6",
    }
    if headers:
        base_headers.update(headers)
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=base_headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(1.2 * (attempt + 1))
    assert last_err is not None
    raise last_err


def normalize_iso_date(raw: str) -> str:
    m = ISO_DATE_RE.search(str(raw or ""))
    if not m:
        return ""
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if 1 <= mo <= 12 and 1 <= d <= 31:
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return ""


def short_date_label(iso_date: str) -> str:
    if not iso_date or len(iso_date) < 10:
        return ""
    return f"{int(iso_date[5:7])}/{int(iso_date[8:10])}"


def classify_official_tag(title: str) -> str:
    t = title.lower()
    if any(k in t for k in ("업데이트", "패치", "개발자", "점검", "사전 안내")):
        return "업데이트"
    if any(k in t for k in ("만료", "기간제", "100일")):
        return "만료 주의"
    if any(k in t for k in ("play points", "해피아워", "프로모션")):
        return "해피아워"
    if "교환소" in t:
        return "교환소"
    if any(k in t for k in ("임무", "지령")):
        return "임무"
    if any(k in t for k in ("패키지", "상품")):
        return "패키지"
    return "이벤트"


def classify_video_category(title: str, is_official: bool = False) -> str:
    t = title.lower()
    if is_official or any(k in t for k in ("업데이트", "패치", "라이브", "티저", "그래플러", "신규 클래스", "개발자", "쿠폰")):
        return "업데이트"
    if any(k in t for k in ("실타래", "다이아", "재화", "수급", "분해", "무과금", "소과금", "과금", "효율", "가성비", "거래소", "패키지")):
        return "재화·공략"
    if any(k in t for k in ("초보", "복귀", "직업", "추천", "꿀팁", "리세")):
        return "직업·초보"
    return "스펙업·서사시"


def is_zeus_related(title: str, is_official: bool = False) -> bool:
    if is_official:
        return True
    t = title.lower()
    if any(noise in t for noise in YOUTUBE_NOISE_KEYWORDS):
        return False
    return any(k in t for k in ZEUS_KEYWORDS)


def extract_post_uuid(url: str) -> str:
    m = POST_UUID_RE.search(str(url or ""))
    return m.group(1) if m else ""


def load_existing() -> dict[str, Any]:
    if not OUTPUT_PATH.exists():
        return {"official": [], "youtube": []}
    try:
        data = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception as exc:
        print(f"[warn] Failed to parse existing news.json: {exc}", file=sys.stderr)
    return {"official": [], "youtube": []}


def parse_nearby_posts(page: str) -> list[dict[str, Any]]:
    """Return the neighbouring posts of the same board embedded in a post page."""
    # The page data sits inside a JS string literal, so decode that literal first, then the JSON in it
    marker = 'nearbyPosts\\":'
    start = page.find(marker)
    if start < 0:
        return []
    decoder = json.JSONDecoder(strict=False)
    try:
        literal, _end = decoder.raw_decode('"' + page[start + len(marker):])
        rows, _end = decoder.raw_decode(literal.lstrip())
    except ValueError as exc:
        print(f"[warn] nearbyPosts parse failed: {exc}", file=sys.stderr)
        return []
    posts: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        uid = str(row.get("publicId") or "")
        title = html.unescape(str(row.get("title") or "")).strip()
        if not POST_UUID_RE.fullmatch(f"/p/{uid}") or not title or not isinstance(row.get("id"), int):
            continue
        posts.append({"no": row["id"], "uid": uid, "title": title, "date": normalize_iso_date(row.get("createdAt"))})
    return posts


def walk_board(board: str, cursors: list[str]) -> list[dict[str, Any]]:
    """Follow nearbyPosts from the last known post up to the newest one (newest first)."""
    found: dict[str, dict[str, Any]] = {}
    for anchor in dict.fromkeys([*cursors, *BOARD_SEEDS[board]]):
        current = anchor
        visited: set[str] = set()
        while current not in visited and len(visited) < MAX_BOARD_HOPS:
            visited.add(current)
            try:
                nearby = parse_nearby_posts(http_get(f"https://zeus.com2us.com/p/{current}", retries=1))
            except Exception as exc:
                print(f"[warn] {board} board post {current[:8]} fetch failed: {exc}", file=sys.stderr)
                break
            for post in nearby:
                found[post["uid"]] = post
            if nearby:
                current = max(nearby, key=lambda x: x["no"])["uid"]
        if found:
            break
    return sorted(found.values(), key=lambda x: x["no"], reverse=True)


def update_post_item(post: dict[str, Any]) -> dict[str, Any]:
    """Date an update notice by the patch day in its title (it is posted the night before)."""
    iso_date, label = post["date"], short_date_label(post["date"])
    m = re.search(r"(\d{1,2})월\s*(\d{1,2})일\s*(\([월화수목금토일]\))?", post["title"])
    if m and iso_date:
        year, month = int(iso_date[:4]), int(m.group(1))
        if iso_date[5:7] == "12" and month == 1:
            year += 1
        iso_date = normalize_iso_date(f"{year}-{month}-{m.group(2)}") or iso_date
        label = short_date_label(iso_date) + (m.group(3) or "")
    return {
        "id": f"off-{post['uid'][:8]}",
        "tag": "업데이트",
        "date": iso_date,
        "dateLabel": label,
        "title": re.sub(r"\s*\[[^\]]*내용\s*(?:추가|수정)[^\]]*\]\s*$", "", post["title"]),
        "url": f"https://zeus.com2us.com/p/{post['uid']}",
        "board": "update",
    }


def fetch_board_posts(existing: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, list[str]], dict[str, Any]]:
    saved = existing.get("boards") if isinstance(existing.get("boards"), dict) else {}
    cursors: dict[str, list[str]] = {}
    items: list[dict[str, Any]] = []
    stats: dict[str, Any] = {}
    oldest = (dt.datetime.now(KST) - dt.timedelta(days=MAX_NOTICE_AGE_DAYS)).strftime("%Y-%m-%d")
    for board in BOARD_SEEDS:
        prev = [str(u) for u in saved.get(board) or [] if POST_UUID_RE.fullmatch(f"/p/{u}")]
        posts = walk_board(board, prev)
        cursors[board] = [p["uid"] for p in posts[:MAX_BOARD_CURSORS]] or prev
        stats[f"{board}Posts"] = len(posts)
        if board == "update":
            updates = [p for p in posts if "업데이트" in p["title"] and "안내" in p["title"]]
            items += [update_post_item(p) for p in updates[:MAX_UPDATE_ITEMS]]
            continue
        notices = [
            p for p in posts
            if p["date"] >= oldest
            and any(k in p["title"] for k in NOTICE_KEYWORDS)
            and not any(k in p["title"] for k in NOTICE_SKIP_KEYWORDS)
        ]
        items += [
            {
                "id": f"off-{p['uid'][:8]}",
                "tag": "패키지" if any(k in p["title"] for k in ("상품", "패키지")) else "공지",
                "date": p["date"],
                "dateLabel": short_date_label(p["date"]),
                "title": p["title"],
                "url": f"https://zeus.com2us.com/p/{p['uid']}",
                "board": "notice",
            }
            for p in notices[:MAX_NOTICE_ITEMS]
        ]
    return items, cursors, stats


def fetch_official_posts() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    stats: dict[str, Any] = {"sitemapOk": False, "roundupOk": False, "eventsComplete": False, "fetchedPosts": 0}
    today_kst = dt.datetime.now(KST).strftime("%Y-%m-%d")
    uuids: list[str] = []
    seen: set[str] = set()

    def add_uuids(text: str) -> None:
        for uid in POST_UUID_RE.findall(text):
            if uid not in seen:
                seen.add(uid)
                uuids.append(uid)

    try:
        sm = http_get(SITEMAP_URL, headers={"Accept": "application/xml,text/xml;q=0.9,*/*;q=0.8"})
        add_uuids(sm)
        stats["sitemapOk"] = True
    except Exception as exc:
        print(f"[warn] Sitemap fetch failed: {exc}", file=sys.stderr)

    try:
        rb = http_get(ROUNDUP_URL)
        add_uuids(rb)
        stats["roundupOk"] = True
    except Exception as exc:
        print(f"[warn] Events roundup fetch failed: {exc}", file=sys.stderr)

    posts: list[dict[str, Any]] = []
    failed = 0
    for uid in uuids[:MAX_SITEMAP_POST_FETCH]:
        url = f"https://zeus.com2us.com/p/{uid}"
        try:
            page = http_get(url, retries=1)
        except Exception as exc:
            print(f"[warn] Official post {uid[:8]} fetch failed: {exc}", file=sys.stderr)
            failed += 1
            continue
        ogt = re.search(r'property="og:title"\s+content="([^"]*)"', page)
        if not ogt:
            ogt = re.search(r"<title[^>]*>(.*?)</title>", page, re.S)
        raw_title = html.unescape(ogt.group(1)).strip() if ogt else ""
        raw_title = re.sub(r"\s*\|\s*제우스:\s*오만의\s*신\s*$", "", raw_title).strip()
        if not raw_title or any(skip in raw_title for skip in SKIP_TITLE_SNIPPETS):
            continue
        # Next.js __next_f embeds backslash-escaped JSON strings; unescape quotes before matching
        unescaped = page.replace('\\"', '"')
        pub_candidates = re.findall(
            r'"(?:publishedAt|datePublished|createdAt|regDate|postedAt)"\s*:\s*"(20\d{2}-\d{2}-\d{2})',
            unescaped,
        )
        valid_dates = [d for d in pub_candidates if d <= today_kst]
        iso_date = valid_dates[0] if valid_dates else ""
        posts.append(
            {
                "id": f"off-{uid[:8]}",
                "tag": classify_official_tag(raw_title),
                "date": iso_date or "2026-01-01",
                "dateLabel": short_date_label(iso_date),
                "title": raw_title,
                "url": url,
            }
        )
    stats["fetchedPosts"] = len(posts)
    stats["eventsComplete"] = bool(
        stats["sitemapOk"] and posts and not failed and len(uuids) <= MAX_SITEMAP_POST_FETCH
    )
    return posts, stats


def fetch_youtube_rss() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    stats: dict[str, Any] = {"channelsOk": 0, "channelsTotal": len(YOUTUBE_CHANNELS), "fetchedVideos": 0}
    items: list[dict[str, Any]] = []
    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
    }

    for ch in YOUTUBE_CHANNELS:
        rss_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={ch['id']}"
        try:
            xml_text = http_get(
                rss_url,
                headers={"User-Agent": "curl/8.5.0", "Accept": "application/atom+xml,application/xml;q=0.9,*/*;q=0.8"},
                retries=2,
            )
            root = ET.fromstring(xml_text)
        except Exception as exc:
            print(f"[warn] YouTube RSS failed for {ch['name']} ({ch['id']}): {exc}", file=sys.stderr)
            continue

        stats["channelsOk"] += 1
        ch_count = 0
        for entry in root.findall("atom:entry", ns):
            if ch_count >= MAX_AUTO_PER_CHANNEL:
                break
            vid_el = entry.find("yt:videoId", ns)
            title_el = entry.find("atom:title", ns)
            pub_el = entry.find("atom:published", ns)
            if vid_el is None or title_el is None:
                continue
            vid = (vid_el.text or "").strip()
            title = html.unescape((title_el.text or "").strip())
            if not VIDEO_ID_RE.match(vid) or not title:
                continue
            if not is_zeus_related(title, is_official=bool(ch["official"])):
                continue
            iso_date = normalize_iso_date(pub_el.text if pub_el is not None else "")
            items.append(
                {
                    "videoId": vid,
                    "category": classify_video_category(title, is_official=bool(ch["official"])),
                    "date": iso_date or dt.datetime.now(KST).strftime("%Y-%m-%d"),
                    "title": title,
                    "channel": ch["name"],
                }
            )
            ch_count += 1

    stats["fetchedVideos"] = len(items)
    return items, stats


def fetch_youtube_api(api_key: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    stats: dict[str, Any] = {"apiUsed": True, "apiOk": False, "fetchedVideos": 0}
    params = urllib.parse.urlencode(
        {
            "part": "snippet",
            "q": "제우스 오만의 신",
            "type": "video",
            "order": "date",
            "maxResults": "12",
            "relevanceLanguage": "ko",
            "regionCode": "KR",
            "key": api_key,
        }
    )
    url = f"https://www.googleapis.com/youtube/v3/search?{params}"
    try:
        raw = http_get(url, retries=1)
        payload = json.loads(raw)
        stats["apiOk"] = True
    except Exception as exc:
        print(f"[warn] YouTube Data API search failed: {exc}", file=sys.stderr)
        return [], stats

    items: list[dict[str, Any]] = []
    for row in payload.get("items") or []:
        vid = str((row.get("id") or {}).get("videoId") or "").strip()
        snip = row.get("snippet") or {}
        title = html.unescape(str(snip.get("title") or "").strip())
        channel = html.unescape(str(snip.get("channelTitle") or "").strip())
        if not VIDEO_ID_RE.match(vid) or not title:
            continue
        is_off = "제우스: 오만의 신" in channel
        if not is_zeus_related(title, is_official=is_off):
            continue
        iso_date = normalize_iso_date(str(snip.get("publishedAt") or ""))
        items.append(
            {
                "videoId": vid,
                "category": classify_video_category(title, is_official=is_off),
                "date": iso_date or dt.datetime.now(KST).strftime("%Y-%m-%d"),
                "title": title,
                "channel": channel,
            }
        )
    stats["fetchedVideos"] = len(items)
    return items, stats


def merge_official(
    existing: list[dict[str, Any]],
    fetched: list[dict[str, Any]],
    board_items: list[dict[str, Any]] | None = None,
    events_complete: bool = False,
) -> list[dict[str, Any]]:
    board_items = board_items or []
    by_key: dict[str, dict[str, Any]] = {}

    def key_of(item: dict[str, Any]) -> str:
        uid = extract_post_uuid(item.get("url", ""))
        return uid or str(item.get("url", "")).strip()

    # Load seeds first, then existing curated/enriched fields, then newly fetched updates
    for src in (SEED_OFFICIAL_NEWS, existing):
        for item in src:
            if not isinstance(item, dict) or not item.get("url") or not item.get("title"):
                continue
            k = key_of(item)
            by_key[k] = dict(item)

    for item in fetched:
        k = key_of(item)
        if k in by_key:
            prev = by_key[k]
            # Preserve curated rich dateLabel/tag/pinned title when already present
            merged = dict(prev)
            if not merged.get("date") and item.get("date"):
                merged["date"] = item["date"]
            if not merged.get("dateLabel") and item.get("dateLabel"):
                merged["dateLabel"] = item["dateLabel"]
            if not merged.get("tag") and item.get("tag"):
                merged["tag"] = item["tag"]
            # Refresh title only if non-pinned item changed cleanly
            if not merged.get("pinned") and len(item.get("title", "")) >= len(merged.get("title", "")):
                merged["title"] = item["title"]
            by_key[k] = merged
        else:
            by_key[k] = dict(item)

    # The sitemap lists every ongoing event, so an event missing from it has ended
    if events_complete:
        live = {key_of(x) for x in fetched}
        by_key = {
            k: v for k, v in by_key.items()
            if k in live or v.get("board") or v.get("tag") == "업데이트"
        }

    for board in ("update", "notice"):
        fresh = [x for x in board_items if x.get("board") == board]
        if not fresh:
            continue
        fresh_keys = {key_of(x) for x in fresh}
        for k, v in list(by_key.items()):
            stale = v.get("board") == board or (
                board == "update" and v.get("tag") == "업데이트" and k not in {key_of(x) for x in fetched}
            )
            if stale and k not in fresh_keys:
                del by_key[k]
        for item in fresh:
            prev = by_key.get(key_of(item)) or {}
            # Keep a curated, more descriptive title when one exists for the same post
            title = max(str(prev.get("title") or ""), item["title"], key=len) if board == "update" else item["title"]
            by_key[key_of(item)] = {**item, "id": prev.get("id") or item["id"], "title": title}

    # Only the newest update notice stays pinned on top
    updates = [x for x in by_key.values() if x.get("tag") == "업데이트"]
    newest = max(updates, key=lambda x: str(x.get("date") or ""), default=None)
    for item in by_key.values():
        item.pop("pinned", None)
        if item is newest:
            item["pinned"] = True

    merged_list = list(by_key.values())
    merged_list.sort(
        key=lambda x: (
            1 if x.get("pinned") else 0,
            str(x.get("date") or ""),
            str(x.get("id") or ""),
        ),
        reverse=True,
    )
    return merged_list[:MAX_OFFICIAL_ITEMS]


def merge_youtube(existing: list[dict[str, Any]], fetched: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for src in (SEED_YOUTUBE_GUIDES, existing):
        for item in src:
            if not isinstance(item, dict):
                continue
            vid = str(item.get("videoId") or "").strip()
            if not VIDEO_ID_RE.match(vid) or not item.get("title"):
                continue
            by_id[vid] = dict(item)

    for item in fetched:
        vid = str(item.get("videoId") or "").strip()
        if not VIDEO_ID_RE.match(vid) or not item.get("title"):
            continue
        if vid in by_id:
            prev = by_id[vid]
            # Keep curated titles/categories for existing entries; enrich channel/date if missing
            if not prev.get("channel") and item.get("channel"):
                prev["channel"] = item["channel"]
            if not prev.get("date") and item.get("date"):
                prev["date"] = item["date"]
        else:
            by_id[vid] = dict(item)

    def _title_tokens(s: str) -> set[str]:
        s = re.sub(r"[^가-힣a-z0-9\s]", " ", s.lower())
        s = s.replace("teaser", "티저")
        stop = {"제우스", "오만의", "신", "update", "공식", "첫", "번째", "신규", "클래스"}
        return {w for w in s.split() if len(w) >= 2 and w not in stop}

    def _is_near_dup(cand: dict[str, Any], kept: list[dict[str, Any]]) -> bool:
        ct = _title_tokens(cand.get("title", ""))
        if not ct:
            return False
        for ex in kept:
            if ex.get("channel") == cand.get("channel") and ex.get("date") == cand.get("date"):
                et = _title_tokens(ex.get("title", ""))
                if et and len(ct & et) / min(len(ct), len(et)) >= 0.6:
                    return True
        return False

    merged_list = list(by_id.values())
    curated_items = [x for x in merged_list if x.get("curated")]
    auto_items = [x for x in merged_list if not x.get("curated")]
    curated_items.sort(key=lambda x: (str(x.get("date") or ""), str(x.get("videoId") or "")), reverse=True)
    auto_items.sort(key=lambda x: (str(x.get("date") or ""), str(x.get("videoId") or "")), reverse=True)
    kept_auto: list[dict[str, Any]] = []
    max_auto = max(0, MAX_YOUTUBE_ITEMS - len(curated_items))
    for item in auto_items:
        if len(kept_auto) >= max_auto:
            break
        if _is_near_dup(item, curated_items + kept_auto):
            continue
        kept_auto.append(item)
    combined = kept_auto + curated_items
    combined.sort(key=lambda x: (str(x.get("date") or ""), str(x.get("videoId") or "")), reverse=True)
    return combined[:MAX_YOUTUBE_ITEMS]


def main() -> int:
    now_kst = dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    existing = load_existing()

    official_fetched, off_stats = fetch_official_posts()
    board_items, board_cursors, board_stats = fetch_board_posts(existing)
    off_stats.update(board_stats)
    yt_rss_fetched, rss_stats = fetch_youtube_rss()

    yt_api_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    yt_api_fetched: list[dict[str, Any]] = []
    api_stats: dict[str, Any] = {"apiUsed": False, "apiOk": False, "fetchedVideos": 0}
    if yt_api_key:
        yt_api_fetched, api_stats = fetch_youtube_api(yt_api_key)

    official_merged = merge_official(
        existing.get("official") or [],
        official_fetched,
        board_items,
        events_complete=bool(off_stats.get("eventsComplete")),
    )
    youtube_merged = merge_youtube(existing.get("youtube") or [], yt_rss_fetched + yt_api_fetched)

    prev_official = existing.get("official") or []
    prev_youtube = existing.get("youtube") or []
    content_changed = (official_merged != prev_official) or (youtube_merged != prev_youtube)

    # Always write updatedAt on first creation or when content changed (or daily check heartbeat)
    output = {
        "schemaVersion": 1,
        "updatedAt": now_kst,
        "schedule": "매일 09:00 KST 자동 업데이트",
        "sources": {
            "official": off_stats,
            "youtubeRss": rss_stats,
            "youtubeApi": api_stats,
        },
        "boards": board_cursors,
        "official": official_merged,
        "youtube": youtube_merged,
    }
    OUTPUT_PATH.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(
        f"[ok] news.json written ({'changed' if content_changed else 'refreshed timestamp'}): "
        f"official={len(official_merged)} (fetched {off_stats['fetchedPosts']}), "
        f"youtube={len(youtube_merged)} (rss {rss_stats['channelsOk']}/{rss_stats['channelsTotal']} "
        f"fetched {rss_stats['fetchedVideos']}, api {api_stats['fetchedVideos']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
