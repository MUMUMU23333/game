# -*- coding: utf-8 -*-
"""chinext_bank_strategy_notifier.py (极简 D 版) 核心引擎与兼容层单元测试"""

import json
import os
import tempfile
import unittest
from datetime import datetime

import numpy as np
import pandas as pd

import chinext_bank_strategy_notifier as lite


def make_df(closes, start="2026-10-01"):
    dates = pd.bdate_range(start=start, periods=len(closes)).strftime("%Y-%m-%d").tolist()
    arr = np.asarray(closes, dtype=float)
    return pd.DataFrame({"date": dates, "open": arr, "high": arr * 1.01, "low": arr * 0.99, "close": arr, "volume": 1e6})


class TestChinextBankLite(unittest.TestCase):
    def test_pool_and_compat_exports(self):
        self.assertEqual(len(lite.ATTACK_POOL), 9)
        self.assertIn("159530", lite.ATTACK_POOL)
        self.assertIn("518880", lite.ASSET_NAMES)
        self.assertIn("601288", lite.ASSET_NAMES)
        self.assertIs(lite.StarBankOmniV58Notifier, lite.StarBankOmniV59Notifier)

    def test_math_guards(self):
        flat = np.ones(40) * 2.0
        self.assertEqual(lite.calc_er(flat), 0.0)
        self.assertEqual(lite.calc_wls_score(flat), (0.0, 0.0))
        up = np.exp(np.linspace(0, 0.30, 40))
        self.assertAlmostEqual(lite.calc_er(up), 1.0, places=6)
        wls, r2 = lite.calc_wls_score(up)
        self.assertGreater(wls, 0.5)
        self.assertAlmostEqual(r2, 1.0, places=5)

    def test_dirty_jump_rejected(self):
        closes = [1.0] * 29 + [1.30]
        ok, reason = lite.validate_kline_df(make_df(closes))
        self.assertFalse(ok)
        self.assertIn("跳空", reason)

    def test_stitch_realtime_bar(self):
        df = make_df([1.0, 1.02, 1.04], start="2026-12-16")
        out = lite.stitch_realtime_bar(df, {"price": 1.06, "open_price": 1.05}, datetime(2026, 12, 21, 14, 48))
        self.assertEqual(len(out), 4)
        self.assertEqual(out["date"].iloc[-1], "2026-12-21")
        self.assertAlmostEqual(float(out["close"].iloc[-1]), 1.06)

    def test_qdii_per_etf_limits(self):
        up = make_df(np.linspace(1.0, 1.5, 45))
        ev_kr_ok = lite.evaluate_single_asset("513310", up, premium_pct=10.5)
        ev_kr_blk = lite.evaluate_single_asset("513310", up, premium_pct=13.5)
        ev_nd_ok = lite.evaluate_single_asset("513100", up, premium_pct=20.0)
        ev_nd_blk = lite.evaluate_single_asset("513100", up, premium_pct=22.5)
        self.assertTrue(ev_kr_ok["eligible"])
        self.assertFalse(ev_kr_blk["eligible"])
        self.assertTrue(ev_nd_ok["eligible"])
        self.assertFalse(ev_nd_blk["eligible"])

    def test_qdii_hold_buffer_5pct(self):
        up = make_df(np.linspace(1.0, 1.5, 45))
        # 513310 at 15%: blocked on new entry (>13%), allowed if held (<=18%), blocked at 18.5%
        self.assertFalse(lite.evaluate_single_asset("513310", up, premium_pct=15.0, is_held=False)["eligible"])
        self.assertTrue(lite.evaluate_single_asset("513310", up, premium_pct=15.0, is_held=True)["eligible"])
        self.assertFalse(lite.evaluate_single_asset("513310", up, premium_pct=18.5, is_held=True)["eligible"])
        # 513100 at 24.5%: blocked on new entry (>22%), allowed if held (<=27%), blocked at 27.5%
        self.assertFalse(lite.evaluate_single_asset("513100", up, premium_pct=24.5, is_held=False)["eligible"])
        self.assertTrue(lite.evaluate_single_asset("513100", up, premium_pct=24.5, is_held=True)["eligible"])
        self.assertFalse(lite.evaluate_single_asset("513100", up, premium_pct=27.5, is_held=True)["eligible"])

        dfs = {c: make_df(np.linspace(1.0, 0.85, 45)) for c in lite.ATTACK_POOL}
        dfs["513310"] = up
        dfs[lite.DEFENSE_GOLD] = make_df([1.0] * 45)
        dfs[lite.DEFENSE_BANK] = make_df([5.0] * 45)
        dec_new = lite.compute_decision(dfs, premiums={"513310": 15.0}, k_slots=1, held_codes=set())
        dec_held = lite.compute_decision(dfs, premiums={"513310": 15.0}, k_slots=1, held_codes={"513310"})
        self.assertNotIn("513310", dec_new["target_weights"])
        self.assertEqual(dec_held["target_weights"], {"513310": 100.0})

    def test_gold_shield_cooldown(self):
        gold_drop = make_df([1.0] * 30 + [0.99, 0.98, 0.97, 0.96, 0.95])
        s0, cd0, _ = lite.update_gold_shield(gold_drop, prev_cooldown=0)
        self.assertTrue(s0)
        self.assertEqual(cd0, 3)

        gold_rebound = make_df([1.0] * 35)
        s1, cd1, _ = lite.update_gold_shield(gold_rebound, prev_cooldown=3)
        s2, cd2, _ = lite.update_gold_shield(gold_rebound, prev_cooldown=cd1)
        s3, cd3, _ = lite.update_gold_shield(gold_rebound, prev_cooldown=cd2)
        s4, cd4, _ = lite.update_gold_shield(gold_rebound, prev_cooldown=cd3)
        self.assertEqual((s1, cd1, s2, cd2, s3, cd3, s4, cd4), (True, 2, True, 1, True, 0, False, 0))

    def test_single_slot_and_lot_orders(self):
        dfs = {c: make_df(np.linspace(1.0, 0.85, 45)) for c in lite.ATTACK_POOL}
        dfs["516860"] = make_df(np.linspace(1.0, 1.4, 45))
        dfs[lite.DEFENSE_GOLD] = make_df([1.0] * 45)
        dfs[lite.DEFENSE_BANK] = make_df([5.0] * 45)
        dec = lite.compute_decision(dfs, premiums={}, k_slots=1, prev_gold_cooldown=0)
        self.assertEqual(dec["target_weights"], {"516860": 100.0})
        self.assertEqual(dec["status"], "SUCCESS")
        self.assertIn("stage_desc", dec)
        orders, rem = lite.compute_lot_orders({"516860": 100.0}, {"516860": 1.031}, 50000.0)
        self.assertEqual(orders[0]["shares"], 48400)
        self.assertGreaterEqual(rem, 0.0)

    def test_state_persistence_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, ".star_bank_state.json")
            lite.save_cooldown_state(2, "2026-12-21", path=p)
            cd, dt = lite.load_cooldown_state(path=p)
            self.assertEqual((cd, dt), (2, "2026-12-21"))
            with open(p, "r", encoding="utf-8") as f:
                raw = json.load(f)
            self.assertEqual(raw["cooldown_date"], "2026-12-21")


if __name__ == "__main__":
    unittest.main(verbosity=2)
