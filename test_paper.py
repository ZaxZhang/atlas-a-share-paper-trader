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
