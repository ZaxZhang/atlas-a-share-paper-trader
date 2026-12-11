import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import atlas
import news


def quote_fields(code, name, price, previous, high, low, stamp="20261211112927",
                 amount="46395687", bid="0.00", ask="0.00", bid_size="0", ask_size="0"):
    fields = [""] * 40
    fields[0], fields[1], fields[2] = "1", name, code[2:]
    fields[3], fields[4], fields[5] = price, previous, previous
    fields[9], fields[10], fields[19], fields[20] = bid, bid_size, ask, ask_size
    fields[30], fields[31], fields[32] = stamp, "0", "0"
    fields[33], fields[34] = high, low
    fields[36], fields[37] = "100", amount
    return "~".join(fields)


def tencent_line(code, name, price, previous, high, low, **kwargs):
    return 'v_' + code + '="' + quote_fields(code, name, price, previous, high, low, **kwargs) + '"'


class QuoteTests(unittest.TestCase):
    def test_parse_index(self):
        fields = quote_fields("sh000001", "上证指数", "3614.50", "3652.71", "3618.52", "3604.43").split("~")
        item = atlas.parse_quote("sh000001", fields)
        self.assertEqual(item["kind"], "index")
        self.assertEqual(item["price"], 361450)
        self.assertEqual(item["previous"], 365271)
        self.assertEqual(item["change"], -3821)
        self.assertEqual(item["change_pct"], -1.05)
        self.assertEqual(item["amount"], 463956870000)
        self.assertEqual(item["time"], "2026-12-11T11:29:27+08:00")

    def test_parse_stock_book(self):
        fields = quote_fields("sh600036", "招商银行", "35.11", "34.90", "35.30", "34.80",
                              bid="35.10", ask="35.12", bid_size="120", ask_size="80").split("~")
        item = atlas.parse_quote("sh600036", fields)
        self.assertEqual(item["kind"], "stock")
        self.assertEqual(item["symbol"], "sh600036")
        self.assertEqual(item["bid"], 3510)
        self.assertEqual(item["ask"], 3512)
        self.assertEqual(item["bid_size"], 12000)
        self.assertEqual(item["ask_size"], 8000)

    def test_rejects_bad_lines(self):
        fields = quote_fields("sh000001", "上证指数", "3614.50", "3652.71", "3618.52", "3604.43").split("~")
        for replacement in ({"1": "深证成指"}, {"3": "0.00"}, {"33": "3600.00", "34": "3620.00"}):
            broken = dict(enumerate(fields))
            broken = [replacement.get(str(index), value) for index, value in broken.items()]
            with self.assertRaises(ValueError):
                atlas.parse_quote("sh000001", broken)
        with self.assertRaises(ValueError):
            atlas.parse_quote("sh000001", fields[:20])

    def test_fetch_board(self):
        lines = [tencent_line(code, name, "3614.50", "3652.71", "3618.52", "3604.43")
                 for code, name in atlas.INDEX_NAMES.items()]
        lines += [tencent_line(code, name, "35.11", "34.90", "35.30", "34.80",
                               bid="35.10", ask="35.12", bid_size="10", ask_size="10")
                  for code, name in atlas.STOCKS.items()]
        response = Mock(content=(";".join(lines) + ";").encode("gbk"))
        response.raise_for_status.return_value = None
        with patch("atlas.httpx.get", return_value=response):
            board = atlas.fetch_board()
        self.assertEqual([item["code"] for item in board["indices"]], list(atlas.INDICES))
        self.assertEqual([item["code"] for item in board["market"]], list(atlas.MARKET))
        self.assertEqual([item["code"] for item in board["stocks"]], list(atlas.STOCKS))

    def test_board_cache_falls_back_to_previous_reading(self):
        lines = [tencent_line(code, name, "3614.50", "3652.71", "3618.52", "3604.43")
                 for code, name in atlas.INDEX_NAMES.items()]
        lines += [tencent_line(code, name, "35.11", "34.90", "35.30", "34.80",
                               bid="35.10", ask="35.12", bid_size="10", ask_size="10")
                  for code, name in atlas.STOCKS.items()]
        response = Mock(content=(";".join(lines) + ";").encode("gbk"))
        response.raise_for_status.return_value = None
        with patch.object(atlas, "CACHE", {}), patch("atlas.httpx.get", return_value=response):
            first = atlas.cached_board()
            with patch("atlas.httpx.get", side_effect=atlas.httpx.ConnectError("down")):
                atlas.CACHE["board"]["at"] = 0  # 让缓存过期，触发失败回退
                second = atlas.cached_board()
        self.assertEqual(first["indices"][0]["price"], second["indices"][0]["price"])
        self.assertIn("上次成功读数", second["notice"])

    def test_minute_payload(self):
        payload = {"code": 0, "data": {"sh000001": {
            "data": {"date": "20261211", "data": ["0930 3616.70 1 1.0", "0931 3610.00 2 2.0"]},
            "qt": {"sh000001": ["1", "上证指数", "000001", "3610.00", "3652.71"]},
        }}}
        response = Mock(content=b"{}")
        response.raise_for_status.return_value = None
        response.json.return_value = payload
        with patch("atlas.httpx.get", return_value=response):
            data = atlas.fetch_minute("sh000001")
        self.assertEqual(data["previous"], 365271)
        self.assertEqual(data["points"], [["0930", 361670], ["0931", 361000]])

    def test_minute_rejects_disorder(self):
        payload = {"code": 0, "data": {"sh000001": {
            "data": {"date": "20261211", "data": ["0931 3610.00 2 2.0", "0930 3616.70 1 1.0"]},
            "qt": {"sh000001": ["1", "上证指数", "000001", "3610.00", "3652.71"]},
        }}}
        response = Mock(content=b"{}")
        response.raise_for_status.return_value = None
        response.json.return_value = payload
        with patch("atlas.httpx.get", return_value=response):
            with self.assertRaises(ValueError):
                atlas.fetch_minute("sh000001")


class SessionTests(unittest.TestCase):
    def test_boundaries(self):
        def at(hour, minute, day=11):
            return datetime(2026, 12, day, hour, minute, tzinfo=atlas.CN)

        self.assertEqual(atlas.session_state(at(9, 14))["state"], "pre")
        self.assertEqual(atlas.session_state(at(9, 20))["state"], "auction")
        self.assertEqual(atlas.session_state(at(9, 30))["state"], "open")
        self.assertTrue(atlas.session_state(at(10, 0))["tradable"])
        self.assertEqual(atlas.session_state(at(11, 30))["state"], "break")
        self.assertEqual(atlas.session_state(at(13, 0))["state"], "open")
        self.assertEqual(atlas.session_state(at(14, 57))["state"], "closing")
        self.assertEqual(atlas.session_state(at(15, 0))["state"], "closed")
        self.assertEqual(atlas.session_state(at(10, 0, day=12))["state"], "closed")
        self.assertFalse(atlas.session_state(at(12, 0))["tradable"])


class NewsTests(unittest.TestCase):
    def now(self, seconds):
        return seconds * 1000 + 60_000

    def test_parse_ths(self):
        payload = json.dumps({"code": "200", "data": {"list": [{
            "title": "央行开展逆回购操作 维护流动性合理充裕",
            "digest": "<p>摘要内容</p>",
            "url": "https://news.10jqka.com.cn/20261211/c1.shtml",
            "ctime": "1796959819",
            "tag": "A股",
        }]}})
        events = news.parse_ths(payload, self.now(1796959819))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["feed"], "ths")
        self.assertEqual(events[0]["summary"], "摘要内容")
        self.assertEqual(events[0]["tag"], "A股")

    def test_parse_ths_rejects_foreign_host(self):
        payload = json.dumps({"code": "200", "data": {"list": [{
            "title": "伪造来源的新闻标题",
            "digest": "",
            "url": "https://evil.example.com/a.shtml",
            "ctime": "1796959819",
        }]}})
        with self.assertRaises(ValueError):
            news.parse_ths(payload, self.now(1796959819))

    def test_parse_sina(self):
        payload = json.dumps({"result": {"status": {"code": 0}, "data": [{
            "title": "沪指午后震荡回升 两市成交额放大",
            "intro": "摘要",
            "url": "https://finance.sina.com.cn/stock/2026-12-11/doc-1.shtml",
            "ctime": "1796959819",
            "media_name": "新浪财经",
        }]}})
        events = news.parse_sina(payload, self.now(1796959819))
        self.assertEqual(events[0]["url"], "https://finance.sina.com.cn/stock/2026-12-11/doc-1.shtml")

    def test_parse_eastmoney_without_article_link(self):
        payload = json.dumps({"code": "1", "data": {"fastNewsList": [{
            "title": "",
            "summary": "【固态电池概念回暖】相关板块盘中走强，多只个股跟涨。",
            "showTime": "2026-12-11 11:26:04",
        }]}})
        events = news.parse_eastmoney(payload, self.now(1796959819))
        self.assertIsNone(events[0]["url"])
        self.assertTrue(events[0]["title"].startswith("【固态电池概念回暖】"))

    def test_archive_dedupes_and_orders(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "news.sqlite3"
            base = 1796959819
            events = news.parse_ths(json.dumps({"code": "200", "data": {"list": [
                {"title": "较早的一条测试新闻标题", "digest": "",
                 "url": "https://news.10jqka.com.cn/20261211/c1.shtml", "ctime": str(base - 60)},
                {"title": "较新的一条测试新闻标题", "digest": "",
                 "url": "https://news.10jqka.com.cn/20261211/c2.shtml", "ctime": str(base)},
            ]}}), self.now(base))
            news.save(events, database=database)
            news.save(events, database=database)
            items = news.latest(limit=10, now_ms=self.now(base), database=database)
        self.assertEqual([item["title"] for item in items],
                         ["较新的一条测试新闻标题", "较早的一条测试新闻标题"])
        self.assertFalse(items[0]["stale"])

    def test_latest_merges_duplicate_titles(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "news.sqlite3"
            base = 1796959819
            title = "同一标题被两家媒体先后转载"
            ths = news.parse_ths(json.dumps({"code": "200", "data": {"list": [{
                "title": title, "digest": "",
                "url": "https://news.10jqka.com.cn/20261211/c4.shtml", "ctime": str(base),
            }]}}), self.now(base))
            sina = news.parse_sina(json.dumps({"result": {"status": {"code": 0}, "data": [{
                "title": title, "intro": "",
                "url": "https://finance.sina.com.cn/stock/2026-12-11/doc-2.shtml",
                "ctime": str(base + 60),
            }]}}), self.now(base + 60))
            news.save(ths, database=database)
            news.save(sina, database=database)
            items = news.latest(limit=10, now_ms=self.now(base + 120), database=database)
        self.assertEqual(len(items), 1)
        self.assertIn("同花顺", items[0]["source"])
        self.assertIn("新浪财经", items[0]["source"])

    def test_latest_marks_stale(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "news.sqlite3"
            base = 1796959819
            events = news.parse_ths(json.dumps({"code": "200", "data": {"list": [{
                "title": "四天前的一条测试新闻标题", "digest": "",
                "url": "https://news.10jqka.com.cn/20261211/c3.shtml", "ctime": str(base),
            }]}}), self.now(base))
            news.save(events, database=database)
            items = news.latest(limit=10, now_ms=self.now(base) + 4 * 24 * 60 * 60 * 1000,
                                database=database)
        self.assertTrue(items[0]["stale"])


if __name__ == "__main__":
    unittest.main()
