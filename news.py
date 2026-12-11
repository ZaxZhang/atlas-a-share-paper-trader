"""A股相关财经新闻：同花顺、新浪财经、东方财富的公开接口。

只保存标题、摘要、原文链接与时间戳，按发布时间倒序展示。
新闻是背景材料，不参与撮合判断，也不作为交易许可条件。
"""

import asyncio
import html
import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

CN = timezone(timedelta(hours=8))
DATABASE = Path(__file__).resolve().parent / "data" / "news.sqlite3"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}
MAX_BYTES = 4 * 1024 * 1024
INTERVAL = 300
RETENTION_MS = 14 * 24 * 60 * 60 * 1000
STALE_MS = 3 * 24 * 60 * 60 * 1000
SOURCES = {
    "ths": {
        "name": "同花顺",
        "category": "A股要闻",
        "url": "https://news.10jqka.com.cn/tapp/news/push/stock/"
               "?page=1&tag=&track=website&pagesize=40",
        "homepage": "https://news.10jqka.com.cn/",
        "hosts": {"news.10jqka.com.cn"},
    },
    "sina": {
        "name": "新浪财经",
        "category": "股市要闻",
        "url": "https://feed.mix.sina.com.cn/api/roll/get"
               "?pageid=153&lid=2517&k=&num=40&page=1",
        "homepage": "https://finance.sina.com.cn/stock/",
        "hosts": {"finance.sina.com.cn", "finance.sina.cn"},
    },
    "eastmoney": {
        "name": "东方财富",
        "category": "7×24 快讯",
        "url": "https://np-weblist.eastmoney.com/comm/web/getFastNewsList"
               "?client=web&biz=web_724&fastColumn=102&sortEnd=&pageSize=40&req_trace=1",
        "homepage": "https://kuaixun.eastmoney.com/",
        "hosts": set(),
    },
}


def clean(value, limit):
    """去标签、解实体、压缩空白，并限制长度。"""
    text = html.unescape(re.sub(r"<[^>]*>", "", str(value or "")))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def link(value, hosts):
    """只接受 https 且主机在白名单内的原文链接。"""
    if not value:
        return None
    raw = str(value).strip()
    parts = urlsplit(raw)
    if (
        parts.scheme != "https"
        or parts.hostname not in hosts
        or parts.username is not None
        or len(raw) > 2048
    ):
        return None
    return parts.geturl()


def within(ms, now_ms):
    return isinstance(ms, int) and 0 < now_ms - ms <= RETENTION_MS


def seconds_to_ms(value, now_ms):
    try:
        ms = int(value) * 1000
    except (TypeError, ValueError):
        return None
    return ms if within(ms, now_ms) else None


def text_to_ms(value, now_ms):
    try:
        stamp = datetime.strptime(str(value).strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=CN)
    except (TypeError, ValueError):
        return None
    ms = int(stamp.timestamp() * 1000)
    return ms if within(ms, now_ms) else None


def event(feed, title, summary, url, published_ms, now_ms, tag=""):
    return {
        "feed": feed,
        "key": (url or title)[:512],
        "title": title,
        "summary": summary,
        "url": url,
        "published_ms": published_ms,
        "received_ms": now_ms,
        "tag": tag,
    }


def parse_ths(payload, now_ms):
    """同花顺 A 股要闻列表。"""
    data = json.loads(payload)
    if str(data.get("code")) != "200" or not isinstance(data.get("data"), dict):
        raise ValueError("同花顺返回异常")
    events = []
    for row in data["data"].get("list") or []:
        if not isinstance(row, dict):
            raise ValueError("同花顺条目异常")
        title = clean(row.get("title"), 200)
        summary = clean(row.get("digest") or row.get("short"), 500)
        url = link(row.get("url"), SOURCES["ths"]["hosts"])
        published_ms = seconds_to_ms(row.get("ctime"), now_ms)
        tag = clean(row.get("tag"), 20)
        if len(title) < 6 or not url or not published_ms:
            continue
        events.append(event("ths", title, summary, url, published_ms, now_ms, tag))
    if not events:
        raise ValueError("同花顺没有可用新闻")
    return events


def parse_sina(payload, now_ms):
    """新浪财经滚动新闻。"""
    data = json.loads(payload)
    result = data.get("result") or {}
    status = result.get("status") or {}
    if status.get("code") != 0 or not isinstance(result.get("data"), list):
        raise ValueError("新浪返回异常")
    events = []
    for row in result["data"]:
        if not isinstance(row, dict):
            raise ValueError("新浪条目异常")
        title = clean(row.get("title"), 200)
        summary = clean(row.get("intro") or row.get("summary") or row.get("wapsummary"), 500)
        url = link(row.get("url"), SOURCES["sina"]["hosts"])
        published_ms = seconds_to_ms(row.get("ctime"), now_ms)
        tag = clean(row.get("media_name"), 20)
        if len(title) < 6 or not url or not published_ms:
            continue
        events.append(event("sina", title, summary, url, published_ms, now_ms, tag))
    if not events:
        raise ValueError("新浪没有可用新闻")
    return events


def parse_eastmoney(payload, now_ms):
    """东方财富 7×24 快讯：通常只有标题与摘要，链接回栏目首页。"""
    data = json.loads(payload)
    if str(data.get("code")) != "1" or not isinstance(data.get("data"), dict):
        raise ValueError("东方财富返回异常")
    events = []
    for row in data["data"].get("fastNewsList") or []:
        if not isinstance(row, dict):
            raise ValueError("东方财富条目异常")
        summary = clean(row.get("summary"), 500)
        title = clean(row.get("title"), 200) or summary[:80]
        published_ms = text_to_ms(row.get("showTime"), now_ms)
        if len(title) < 6 or not published_ms:
            continue
        # 快讯没有稳定的逐条链接，宁可不放外链，也不伪造地址。
        events.append(event("eastmoney", title, summary, None, published_ms, now_ms, "快讯"))
    if not events:
        raise ValueError("东方财富没有可用新闻")
    return events


PARSERS = {"ths": parse_ths, "sina": parse_sina, "eastmoney": parse_eastmoney}


def save(events, database=DATABASE):
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS events (
                feed TEXT NOT NULL, key TEXT NOT NULL, title TEXT NOT NULL,
                summary TEXT NOT NULL, url TEXT, published_ms INTEGER NOT NULL,
                received_ms INTEGER NOT NULL, tag TEXT NOT NULL,
                PRIMARY KEY(feed, key)
            ) WITHOUT ROWID
        """)
        db.executemany(
            "INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (item["feed"], item["key"], item["title"], item["summary"], item["url"],
                 item["published_ms"], item["received_ms"], item["tag"])
                for item in events
            ],
        )
        db.execute(
            "DELETE FROM events WHERE published_ms < ?",
            (int(time.time() * 1000) - RETENTION_MS,),
        )


def latest(limit=40, now_ms=None, database=DATABASE):
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    if not database.exists():
        return []
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            """SELECT feed, title, summary, url, published_ms, received_ms, tag
               FROM events WHERE published_ms <= ?
               ORDER BY published_ms DESC, feed LIMIT ?""",
            (now_ms, limit),
        ).fetchall()
    items = []
    index = {}
    for feed, title, summary, url, published_ms, received_ms, tag in rows:
        spec = SOURCES.get(feed, {"name": feed, "category": "财经", "homepage": None})
        if title in index:
            # 同一标题被多家转载时只保留最新一条，并合并来源署名与可用的原文链接。
            merged = index[title]
            if spec["name"] not in merged["source"]:
                merged["source"] += " / " + spec["name"]
            if not merged["url"] and url:
                merged["url"] = url
            if not merged["summary"] and summary:
                merged["summary"] = summary
            continue
        item = {
            "source": spec["name"],
            "category": spec["category"],
            "homepage": spec["homepage"],
            "title": title,
            "summary": summary,
            "url": url,
            "published_ms": published_ms,
            "received_ms": received_ms,
            "tag": tag,
            "stale": now_ms - published_ms > STALE_MS,
        }
        index[title] = item
        items.append(item)
    return items


async def fetch(client, url):
    body = bytearray()
    async with client.stream("GET", url) as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > MAX_BYTES:
                raise ValueError("响应过大")
            body.extend(chunk)
    return body.decode("utf-8-sig")


async def collect(state):
    async with httpx.AsyncClient(timeout=12, headers=HEADERS, follow_redirects=False) as client:
        while True:
            for key, spec in SOURCES.items():
                checked = int(time.time() * 1000)
                try:
                    payload = await fetch(client, spec["url"])
                    events = PARSERS[key](payload, checked)
                    await asyncio.to_thread(save, events)
                    state[key] = {"status": "available", "checked_ms": checked,
                                  "count": len(events)}
                except (httpx.HTTPError, ValueError, KeyError, TypeError, sqlite3.Error, OSError):
                    state[key] = {"status": "unavailable", "checked_ms": checked, "count": 0}
                await asyncio.sleep(0.5)
            await asyncio.sleep(INTERVAL)
