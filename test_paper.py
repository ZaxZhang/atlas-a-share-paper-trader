import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from fastapi import HTTPException
import atlas


class TradingTests(unittest.TestCase):
    def test_t1_duplicate_and_stale(self):
        stamp = datetime(2026,12,10,10,0,tzinfo=atlas.CN)
        q = dict(time=stamp.isoformat(), bid=999, ask=1000, bid_size=1000, ask_size=1000)
        order = atlas.Order(id=uuid4(),symbol="sh600036",side="buy",qty=100,evidence="测试成交依据")
        with tempfile.TemporaryDirectory() as tmp, patch.object(atlas,"DB",Path(tmp)/"ledger.db"), patch.object(atlas,"now",return_value=stamp) as clock:
            first = atlas.fill(order,q)
            self.assertEqual(first, atlas.fill(order,q))
            self.assertEqual(atlas.account()["holdings"][0]["qty"],100)
            self.assertEqual(atlas.account()["holdings"][0]["sellable"], 0)
            sell = order.model_copy(update=dict(side="sell",id=uuid4()))
            with self.assertRaises(HTTPException):
                atlas.fill(sell,q)
            clock.return_value = stamp + timedelta(days=1)
            with self.assertRaises(HTTPException):
                atlas.fill(sell,q)
            q["time"] = clock.return_value.isoformat()
            self.assertEqual(atlas.account()["holdings"][0]["sellable"], 100)
            atlas.fill(sell,q)
            self.assertEqual(atlas.account()["holdings"],[])
            self.assertLess(atlas.account()["cash"],atlas.INITIAL)
            self.assertEqual(atlas.account()["realized"], atlas.account()["cash"] - atlas.INITIAL)
            self.assertEqual(atlas.account()["fill_count"], 2)


    def test_watchlist_buy_and_sell_after_removal(self):
        from contextlib import closing

        stamp = datetime(2026, 12, 10, 10, tzinfo=atlas.CN)
        quote = dict(time=stamp.isoformat(), bid=999, ask=1000, bid_size=1000, ask_size=1000)
        order = atlas.Order(id=uuid4(), symbol="sh600519", side="buy", qty=100, evidence="test evidence")
        with tempfile.TemporaryDirectory() as tmp, patch.object(atlas, "DB", Path(tmp) / "ledger.db"), patch.object(atlas, "now", return_value=stamp) as clock:
            with self.assertRaises(HTTPException):
                atlas.fill(order, quote, check_universe=True)
            with closing(atlas.connect()) as db, db:
                db.execute("INSERT INTO watchlist VALUES (?, ?)", (order.symbol, "Moutai"))
            self.assertIn(order.symbol, atlas.market()["stocks"])
            atlas.fill(order, quote, check_universe=True)
            with closing(atlas.connect()) as db, db:
                db.execute("DELETE FROM watchlist")
            self.assertIn(order.symbol, atlas.market()["stocks"])
            clock.return_value += timedelta(days=1)
            quote["time"] = clock.return_value.isoformat()
            sell = order.model_copy(update={"id": uuid4(), "side": "sell"})
            atlas.fill(sell, quote, check_universe=True)
            self.assertNotIn(order.symbol, atlas.market()["stocks"])

    def test_protection_limit_and_trade_state(self):
        stamp = datetime(2026, 12, 10, 10, tzinfo=atlas.CN)
        quote = dict(time=stamp.isoformat(), bid=999, ask=1000, bid_size=1000, ask_size=1000)
        order = atlas.Order(id=uuid4(), symbol="sh600036", side="buy", qty=100,
                            evidence="test evidence", limit_cents=999)
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            atlas, "DB", Path(tmp) / "ledger.db"
        ), patch.object(atlas, "now", return_value=stamp):
            with self.assertRaises(HTTPException):
                atlas.fill(order, quote)
            self.assertEqual(atlas.trade_state(order.symbol)["fills"], [])
            accepted = order.model_copy(update={"limit_cents": 1000})
            self.assertEqual(atlas.fill(accepted, quote), atlas.fill(accepted, quote))
            with self.assertRaises(HTTPException):
                atlas.fill(order, quote)
            state = atlas.trade_state(order.symbol)
            self.assertEqual(state["qty"], 100)
            self.assertEqual(state["sellable"], 0)
            self.assertEqual(state["fills"][0]["price"], 1000)
            self.assertLess(state["cash"], atlas.INITIAL)

    def test_pending_order_fill_cancel_and_expiry(self):
        from types import SimpleNamespace

        stamp = datetime(2026, 12, 10, 10, tzinfo=atlas.CN)
        request = SimpleNamespace(headers={"origin": "http://localhost"},
                                  url=SimpleNamespace(scheme="http", netloc="localhost"))
        quote = dict(time=stamp.isoformat(), bid=999, ask=1000, bid_size=1000, ask_size=1000)
        order = atlas.Order(id=uuid4(), symbol="sh600036", side="buy", qty=100,
                            evidence="test evidence", limit_cents=1000)
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            atlas, "DB", Path(tmp) / "ledger.db"
        ), patch.object(atlas, "now", return_value=stamp) as clock, patch.object(atlas, "quote", return_value=quote):
            cancelled = order.model_copy(update={"id": uuid4()})
            waiting = order.model_copy(update={"id": uuid4(), "limit_cents": 999})
            for item in (order, cancelled, waiting):
                self.assertEqual(atlas.place_pending(item, request)["status"], "open")
            atlas.cancel_pending(cancelled.id, request)
            atlas.process_pending()
            atlas.process_pending()
            states = {item["id"]: item["status"] for item in atlas.pending_orders(order.symbol)}
            self.assertEqual(states, {str(order.id): "filled", str(cancelled.id): "cancelled", str(waiting.id): "open"})
            self.assertEqual(len(atlas.trade_state(order.symbol)["fills"]), 1)
            clock.return_value = stamp.replace(hour=15)
            atlas.process_pending()
            self.assertEqual(atlas.pending_orders(order.symbol)[0]["status"], "expired")

    def test_backtest_signal_uses_previous_close(self):
        rows = [
            dict(open=100, close=100, ma20=100),
            dict(open=100, close=200, ma20=110),
            dict(open=200, close=200, ma20=120),
        ]
        result = atlas.backtest_window(rows, 1, "ma20")
        self.assertLess(result["return_pct"], 0)
        self.assertEqual(result["executions"], 2)
