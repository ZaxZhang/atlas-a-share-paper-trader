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
            sell = order.model_copy(update=dict(side="sell",id=uuid4()))
            with self.assertRaises(HTTPException):
                atlas.fill(sell,q)
            clock.return_value = stamp + timedelta(days=1)
            with self.assertRaises(HTTPException):
                atlas.fill(sell,q)
            q["time"] = clock.return_value.isoformat()
            atlas.fill(sell,q)
            self.assertEqual(atlas.account()["holdings"],[])
            self.assertLess(atlas.account()["cash"],atlas.INITIAL)

