"""ATLAS A股模拟交易：指数行情、新闻背景、模拟撮合与复盘账本。

行情与新闻都来自公开接口；任何一项异常都不能被当成成交依据。
"""

import asyncio
import sqlite3
import threading
import time
from contextlib import asynccontextmanager, closing
from datetime import datetime, timedelta, timezone
from datetime import time as wall
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Literal
from uuid import UUID

import httpx
import news
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
import auth

HOME = Path(__file__).resolve().parent
DB = HOME / "data" / "paper.sqlite3"
CN = timezone(timedelta(hours=8))
STOCKS = {"sh600036": "招商银行", "sh601398": "工商银行", "sz000001": "平安银行"}
INDICES = {
    "sh000001": "上证指数",
    "sz399001": "深证成指",
    "sz399006": "创业板指",
    "sh000688": "科创50",
    "sh000300": "沪深300",
    "bj899050": "北证50",
}
# 深证综指只用于统计深市成交额，不单独展示卡片。
MARKET = {"sz399106": "深证综指"}
INDEX_NAMES = {**INDICES, **MARKET}
INITIAL = 10000000  # RMB cents
QUOTE_URL = "https://qt.gtimg.cn/q="
MINUTE_URL = "https://web.ifzq.gtimg.cn/appstock/app/minute/query?code="
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
CACHE = {}
CACHE_LOCK = threading.Lock()


def cents(value):
    return int((Decimal(value) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def now():
    return datetime.now(CN)


def percentage(price, previous):
    return float(round((Decimal(price) / Decimal(previous) - 1) * 100, 2))


def session_state(stamp):
    """仅用于展示的交易时段标签，与 gate 的严格判定保持一致。"""
    if stamp.weekday() >= 5:
        return {"state": "closed", "label": "周末休市", "tradable": False}
    t = stamp.time()
    if t < wall(9, 15):
        return {"state": "pre", "label": "未开盘", "tradable": False}
    if t < wall(9, 25):
        return {"state": "auction", "label": "开盘集合竞价", "tradable": False}
    if t < wall(9, 30):
        return {"state": "pre", "label": "等待开盘", "tradable": False}
    if t < wall(11, 30):
        return {"state": "open", "label": "连续竞价（上午）", "tradable": True}
    if t < wall(13, 0):
        return {"state": "break", "label": "午间休市", "tradable": False}
    if t < wall(14, 57):
        return {"state": "open", "label": "连续竞价（下午）", "tradable": True}
    if t < wall(15, 0):
        return {"state": "closing", "label": "收盘集合竞价", "tradable": False}
    return {"state": "closed", "label": "已收盘", "tradable": False}


def gate(q, stamp):
    dt = datetime.fromisoformat(q["time"])
    t = stamp.time()
    if stamp.weekday() >= 5 or not (wall(9, 30) <= t < wall(11, 30) or wall(13) <= t < wall(14, 57)):
        return "连续竞价时段外"
    if not 0 <= (stamp - dt).total_seconds() <= 20:
        return "报价过期或时间异常"
    if not (0 < q["bid"] <= q["ask"] and q["bid_size"] > 0 and q["ask_size"] > 0):
        return "双边盘口不足"
    return ""


def quote(symbol):
    if symbol not in STOCKS:
        raise HTTPException(422, "股票不在观察池")
    try:
        r = httpx.get(QUOTE_URL + symbol, timeout=5, headers={"User-Agent": UA})
        r.raise_for_status()
        prefix, payload = r.content.decode("gbk").split('="', 1)
        f = payload.split("~")
        if prefix.strip() != "v_" + symbol or f[2] != symbol[2:] or min(cents(f[3]), cents(f[4])) <= 0:
            raise ValueError()
        q = dict(symbol=symbol, price=cents(f[3]), previous=cents(f[4]), bid=cents(f[9]),
                 ask=cents(f[19]), bid_size=int(f[10])*100, ask_size=int(f[20])*100,
                 time=datetime.strptime(f[30], "%Y%m%d%H%M%S").replace(tzinfo=CN).isoformat(),
                 source="腾讯行情")
        q["reason"] = gate(q, now())
        return q
    except (httpx.HTTPError, ArithmeticError, ValueError, IndexError):
        raise HTTPException(503, "腾讯行情不可用，本次禁止成交")


def parse_quote(code, fields):
    """解析腾讯行情一行，指数与个股共用基础字段。"""
    if len(fields) < 38:
        raise ValueError("行情字段不足")
    if fields[2] != code[2:]:
        raise ValueError("证券代码不一致")
    price = cents(fields[3])
    previous = cents(fields[4])
    if price <= 0 or previous <= 0:
        raise ValueError("行情价格异常")
    stamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S").replace(tzinfo=CN)
    try:
        amount = int(Decimal(fields[37] or "0") * 10000)
    except ArithmeticError:
        amount = 0
    base = dict(code=code, name="", price=price, previous=previous, open=cents(fields[5]),
                change=price - previous, change_pct=percentage(price, previous),
                amount=amount, time=stamp.isoformat())
    high, low = cents(fields[33]), cents(fields[34])
    if code in INDEX_NAMES:
        if fields[1] != INDEX_NAMES[code] or not 0 < low <= price <= high:
            raise ValueError("指数行情异常")
        return dict(base, kind="index", name=INDEX_NAMES[code], high=high, low=low)
    if code not in STOCKS:
        raise ValueError("未知证券")
    if fields[1] != STOCKS[code]:
        raise ValueError("证券名称不一致")
    return dict(base, kind="stock", symbol=code, name=STOCKS[code], high=max(high, 0), low=max(low, 0),
                bid=cents(fields[9]), bid_size=max(int(fields[10]), 0) * 100,
                ask=cents(fields[19]), ask_size=max(int(fields[20]), 0) * 100)


def fetch_board():
    codes = [*INDEX_NAMES, *STOCKS]
    response = httpx.get(QUOTE_URL + ",".join(codes), timeout=5, headers={"User-Agent": UA})
    response.raise_for_status()
    if len(response.content) > 512 * 1024:
        raise ValueError("行情响应过大")
    rows = {}
    for line in response.content.decode("gbk").split(";"):
        line = line.strip()
        if not line:
            continue
        head, separator, payload = line.partition('="')
        if not separator or not head.startswith("v_"):
            raise ValueError("行情格式异常")
        code = head[2:]
        if code in rows or (code not in INDEX_NAMES and code not in STOCKS):
            raise ValueError("行情代码异常")
        rows[code] = parse_quote(code, payload.rstrip('"').split("~"))
    if set(rows) != set(codes):
        raise ValueError("行情数据不完整")
    return {"indices": [rows[code] for code in INDICES],
            "market": [rows[code] for code in MARKET],
            "stocks": [rows[code] for code in STOCKS]}


def cached_board():
    """5 秒内复用同一份快照；失败时只能退回上一份成功读数。"""
    started = time.monotonic()
    with CACHE_LOCK:
        entry = CACHE.get("board")
    if entry and started - entry["at"] < 5:
        return entry["data"]
    try:
        data = fetch_board()
    except (httpx.HTTPError, ValueError, ArithmeticError, IndexError, KeyError):
        with CACHE_LOCK:
            entry = CACHE.get("board")
        if not entry:
            raise HTTPException(503, "行情源不可用，请稍后重试") from None
        return dict(entry["data"],
                    notice="行情源暂时不可用，以下为上次成功读数 " + entry["data"]["fetched_at"][11:19])
    data["fetched_at"] = now().isoformat()
    with CACHE_LOCK:
        CACHE["board"] = {"at": started, "data": data}
    return data


def fetch_minute(code):
    response = httpx.get(MINUTE_URL + code, timeout=5, headers={"User-Agent": UA})
    response.raise_for_status()
    if len(response.content) > 1024 * 1024:
        raise ValueError("分时响应过大")
    payload = response.json()
    if payload.get("code") != 0:
        raise ValueError("分时返回异常")
    node = (payload.get("data") or {}).get(code) or {}
    table = node.get("data") or {}
    day = str(table.get("date") or "")
    if len(day) != 8 or not day.isdigit():
        raise ValueError("分时日期异常")
    rows = table.get("data") or []
    if not 2 <= len(rows) <= 300:
        raise ValueError("分时数据不足")
    points = []
    for row in rows:
        parts = str(row).split()
        if len(parts) != 4 or len(parts[0]) != 4 or not parts[0].isdigit():
            raise ValueError("分时格式异常")
        price = cents(parts[1])
        if price <= 0:
            raise ValueError("分时价格异常")
        points.append([parts[0], price])
    if any(left[0] >= right[0] for left, right in zip(points, points[1:])):
        raise ValueError("分时顺序异常")
    previous = 0
    quote_fields = (node.get("qt") or {}).get(code) or []
    if len(quote_fields) > 4:
        previous = cents(quote_fields[4])
    if previous <= 0:
        previous = points[0][1]
    return {"code": code, "name": INDICES[code], "date": day, "previous": previous,
            "points": points, "source": "腾讯行情分时"}


def cached_minute(code):
    key = "minute:" + code
    started = time.monotonic()
    with CACHE_LOCK:
        entry = CACHE.get(key)
    if entry and started - entry["at"] < 20:
        return entry["data"]
    try:
        data = fetch_minute(code)
    except (httpx.HTTPError, ValueError, ArithmeticError, IndexError, KeyError):
        with CACHE_LOCK:
            entry = CACHE.get(key)
        if not entry:
            raise HTTPException(503, "分时数据暂不可用") from None
        return dict(entry["data"], notice="分时源暂时不可用，以下为上次成功读数")
    with CACHE_LOCK:
        CACHE[key] = {"at": started, "data": data}
    return data


def connect():
    DB.parent.mkdir(exist_ok=True)
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS fills
        (id TEXT PRIMARY KEY, symbol TEXT, side TEXT, qty INTEGER, price INTEGER,
         fee INTEGER, cash_delta INTEGER, day TEXT, stamp TEXT, evidence TEXT, quote_time TEXT)""")
    return db


def balance(db):
    return INITIAL + db.execute("SELECT coalesce(sum(cash_delta),0) FROM fills").fetchone()[0]


def holdings(db):
    """先进先出还原剩余持仓与成本（分）。"""
    books = {}
    for row in db.execute("SELECT symbol, side, qty, price, fee FROM fills ORDER BY rowid"):
        book = books.setdefault(row["symbol"], [])
        if row["side"] == "buy":
            unit = Decimal(row["price"] * row["qty"] + row["fee"]) / Decimal(row["qty"])
            book.append([row["qty"], unit])
        else:
            remaining = row["qty"]
            while remaining:
                if not book:
                    raise sqlite3.IntegrityError("成交账本出现无持仓卖出")
                take = min(remaining, book[0][0])
                book[0][0] -= take
                remaining -= take
                if book[0][0] == 0:
                    book.pop(0)
    result = []
    for symbol, book in books.items():
        qty = sum(lot[0] for lot in book)
        if qty > 0:
            cost = int(sum((Decimal(lot[0]) * lot[1] for lot in book), Decimal(0))
                       .quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            result.append({"symbol": symbol, "name": STOCKS.get(symbol, symbol),
                           "qty": qty, "cost": cost})
    return result


class Order(BaseModel):
    id: UUID
    symbol: str
    side: Literal["buy", "sell"]
    qty: int = Field(strict=True, ge=100, le=100000, multiple_of=100)
    evidence: str = Field(min_length=4, max_length=500)


def fill(order, q):
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute("SELECT * FROM fills WHERE id=?", (str(order.id),)).fetchone()
        if previous:
            if (previous["symbol"], previous["side"], previous["qty"], previous["evidence"]) != (order.symbol, order.side, order.qty, order.evidence.strip()):
                raise HTTPException(409, "请求编号已使用")
            return dict(previous)
        stamp = now()
        day = stamp.date().isoformat()
        buying = order.side == "buy"
        reason = gate(q, stamp)
        if reason or len(order.evidence.strip()) < 4:
            raise HTTPException(409, reason or "请记录判断依据")
        price = q["ask" if buying else "bid"]
        if order.qty > q["ask_size" if buying else "bid_size"]:
            raise HTTPException(409, "一档对手量不足")
        gross = order.qty * price
        fee = max(500, (gross*3+5000)//10000) + (gross+50000)//100000
        if not buying:
            fee += (gross*5+5000)//10000
        delta = -gross-fee if buying else gross-fee
        eligible = db.execute("""SELECT coalesce(sum(CASE WHEN side='sell' THEN -qty
            WHEN day < ? THEN qty ELSE 0 END),0) FROM fills WHERE symbol=?""", (day, order.symbol)).fetchone()[0]
        if balance(db)+delta < 0 or (not buying and eligible < order.qty):
            raise HTTPException(409, "现金或 T+1 可卖数量不足")
        db.execute("INSERT INTO fills VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (str(order.id),order.symbol,order.side,order.qty,price,fee,delta,day,
                    stamp.isoformat(),order.evidence.strip(),q["time"]))
        return dict(db.execute("SELECT * FROM fills WHERE id=?", (str(order.id),)).fetchone())


def with_age(rows, stamp):
    result = []
    for row in rows:
        item = dict(row)
        try:
            item["age_s"] = max(0, int((stamp - datetime.fromisoformat(row["time"])).total_seconds()))
        except (TypeError, ValueError):
            item["age_s"] = None
        result.append(item)
    return result


@asynccontextmanager
async def lifespan(app):
    app.state.news = {}
    task = asyncio.create_task(news.collect(app.state.news))
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


app = FastAPI(title="ATLAS A股模拟交易", lifespan=lifespan)
app.middleware("http")(auth.guard)
app.include_router(auth.router)


@app.get("/")
def dashboard():
    return FileResponse(HOME / "dashboard.html", media_type="text/html")


@app.get("/api/market")
def market():
    return {"stocks": STOCKS, "indices": INDICES, "initial": INITIAL}


@app.get("/api/overview")
def overview():
    stamp = now()
    board = cached_board()
    return {"session": session_state(stamp), "now": stamp.isoformat(), "initial": INITIAL,
            "indices": with_age(board["indices"], stamp),
            "market": with_age(board["market"], stamp),
            "stocks": with_age(board["stocks"], stamp),
            "fetched_at": board["fetched_at"], "notice": board.get("notice", "")}


@app.get("/api/chart/{code}")
def chart(code: str):
    if code not in INDICES:
        raise HTTPException(404, "只提供观察指数的分时")
    return cached_minute(code)


@app.get("/api/quote/{symbol}")
def market_quote(symbol: str):
    return quote(symbol)


@app.get("/api/account")
def account():
    with closing(connect()) as db:
        rows = db.execute("SELECT * FROM fills ORDER BY rowid DESC LIMIT 200").fetchall()
        return {"cash": balance(db), "initial": INITIAL, "holdings": holdings(db),
                "fills": [dict(row) for row in rows]}


@app.get("/api/news")
def news_status(request: Request):
    try:
        events = news.latest(limit=40)
    except (sqlite3.Error, OSError):
        raise HTTPException(503, "新闻归档暂不可用") from None
    state = getattr(request.app.state, "news", {})
    return {"events": events, "sources": {
        key: {**{field: spec[field] for field in ("name", "category", "homepage")},
              **(state.get(key) or {"status": "connecting"})}
        for key, spec in news.SOURCES.items()
    }}


@app.post("/api/order")
def submit(order: Order, request: Request):
    if not auth.same_origin(request):
        raise HTTPException(403)
    return fill(order, quote(order.symbol))
