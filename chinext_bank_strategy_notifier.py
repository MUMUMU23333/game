# -*- coding: utf-8 -*-
"""
科创-银行轮动策略 · 极简 D 版 (5万元小资金专属 · 线上/线下统一部署版)
--------------------------------------------------------------------------------
核心配置:
  • 9 只核心进攻 + 2 只极简防守 (518880 黄金 + 601988 中国银行)
  • 单槽 100% 集中轮动 (支持 --slots 2 一键切双槽 50%/50%)
  • WLS15 × (0.5 + ER20) 打分 + ER(20) ≥ 0.25 + 均线多头锁
  • 黄金破位盾带 3 个交易日冷却期 (消灭 1 日往返闪跳摩擦)
  • QDII 分标的溢价过热锁 (513310 中韩半>13%, 513100 纳指>22% 拦截)
  • 5 万元整手下单换算 (100 股整数倍 + 零头现金提示)
  • 兼容 V5.9 Apex-Master 全部上游调度与下游接口 (StarBankOmniV59Notifier / ASSET_NAMES)
"""

import argparse
import base64
import hashlib
import hmac
import json
import math
import os
import sys
import time
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

# ============================ 极简 D 核心配置 ============================
ATTACK_POOL: List[str] = [
    "513100",  # 纳指ETF国泰 (QDII)
    "515880",  # 通信ETF国泰
    "513310",  # 中韩半导体ETF华泰柏瑞 (QDII)
    "588170",  # 科创半导体ETF华夏
    "516860",  # 金融科技ETF博时
    "159530",  # 机器人ETF易方达
    "159206",  # 卫星ETF永赢
    "159985",  # 豆粕ETF华夏 (零相关压回撤锚)
    "501046",  # 财通福鑫定开混合LOF (5万元单槽零冲击)
]

DEFENSE_GOLD = "518880"
DEFENSE_BANK = "601988"

# 分标的溢价上限 (%)：适配场外停申购/额度受限后的常态溢价中枢，仅拦截情绪加速过热段
QDII_PREMIUM_LIMITS: Dict[str, float] = {
    "513310": 13.0,
    "513100": 22.0,
}
QDII_HOLD_BUFFER = 5.0        # 已持仓宽限 +5% 缓冲 (开仓 13%/22%，持仓红线 18%/27%)
QDII_CODES = set(QDII_PREMIUM_LIMITS.keys())

ASSET_NAMES: Dict[str, str] = {
    "513100": "纳指ETF国泰",
    "515880": "通信ETF国泰",
    "513310": "中韩半导体ETF华泰柏瑞",
    "588170": "科创半导体ETF华夏",
    "516860": "金融科技ETF博时",
    "159530": "机器人ETF易方达",
    "159206": "卫星ETF永赢",
    "159985": "豆粕ETF华夏",
    "501046": "财通福鑫定开混合LOF",
    "518880": "黄金ETF华安",
    "601988": "中国银行",
}

WLS_WINDOW = 15
ER_WINDOW = 20
ER_FLOOR = 0.25
DEFAULT_SLOTS = 1             # 极简 D 默认单槽 100%
GOLD_SHIELD_COOLDOWN_DAYS = 3 # 黄金破位盾触发后冷却 3 个交易日
QDII_PREMIUM_LIMIT = 5.0      # 兜底默认值 (仅用于未单独配置上限的 QDII)
MAX_SINGLE_DAY_JUMP = 0.22    # 单日涨跌 > 22% 视作脏数据跳过
MIN_BARS_REQUIRED = 25

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_FILE = os.path.join(BASE_DIR, ".chinext_bank_push_cache.json")
STATE_FILE = os.path.join(BASE_DIR, ".star_bank_state.json")
CHINEXT_BANK_WEBHOOK = os.environ.get("CHINEXT_BANK_WEBHOOK", "").strip()
ALL_CODES: List[str] = list(dict.fromkeys(ATTACK_POOL + [DEFENSE_GOLD, DEFENSE_BANK]))


def get_market_prefix(code: str) -> str:
    return "sh" if str(code).startswith(("51", "52", "56", "58", "60", "68", "50")) else "sz"


# ============================ 纯数学与防呆守卫 ============================
def calc_er(closes: np.ndarray, window: int = ER_WINDOW) -> float:
    if closes is None or len(closes) < window + 1:
        return 0.0
    seg = closes[-(window + 1) :]
    if not np.all(np.isfinite(seg)) or np.any(seg <= 0):
        return 0.0
    net = abs(float(seg[-1] - seg[0]))
    path = float(np.sum(np.abs(np.diff(seg))))
    if path <= 1e-12 or not math.isfinite(path):
        return 0.0
    return max(0.0, min(1.0, net / path))


def calc_wls_score(closes: np.ndarray, window: int = WLS_WINDOW) -> Tuple[float, float]:
    if closes is None or len(closes) < window:
        return 0.0, 0.0
    seg = closes[-window:]
    if not np.all(np.isfinite(seg)) or np.any(seg <= 0):
        return 0.0, 0.0
    y = np.log(seg.astype(float))
    x = np.arange(window, dtype=float)
    w = np.linspace(1.0, 2.0, window)
    w_sum = float(np.sum(w))
    x_bar = float(np.sum(w * x) / w_sum)
    y_bar = float(np.sum(w * y) / w_sum)
    denom = float(np.sum(w * (x - x_bar) ** 2))
    if denom <= 1e-12:
        return 0.0, 0.0
    slope = float(np.sum(w * (x - x_bar) * (y - y_bar)) / denom)
    intercept = y_bar - slope * x_bar
    ss_res = float(np.sum(w * (y - (slope * x + intercept)) ** 2))
    ss_tot = float(np.sum(w * (y - y_bar) ** 2))
    if ss_tot <= 1e-12:
        return 0.0, 0.0
    r2 = max(0.0, min(1.0, 1.0 - ss_res / ss_tot))
    ann_ret = math.exp(max(-10.0, min(10.0, slope * 250.0))) - 1.0
    score = ann_ret * r2
    return (score, r2) if math.isfinite(score) else (0.0, 0.0)


def validate_kline_df(df: pd.DataFrame) -> Tuple[bool, str]:
    if df is None or df.empty:
        return False, "空K线"
    if not {"date", "open", "high", "low", "close"}.issubset(set(df.columns)):
        return False, "缺OHLC列"
    if len(df) < MIN_BARS_REQUIRED:
        return False, f"样本不足({len(df)}<{MIN_BARS_REQUIRED})"
    closes = pd.to_numeric(df["close"], errors="coerce").values[-MIN_BARS_REQUIRED:]
    if not np.all(np.isfinite(closes)) or np.any(closes <= 0):
        return False, "近25日含非正或NaN价"
    max_jump = float(np.max(np.abs(closes[1:] / closes[:-1] - 1.0)))
    if max_jump > MAX_SINGLE_DAY_JUMP:
        return False, f"疑似脏跳空({max_jump*100:.1f}%)"
    return True, "OK"


def stitch_realtime_bar(df: pd.DataFrame, quote: Optional[dict], now_dt: datetime) -> pd.DataFrame:
    if df is None or df.empty or not quote:
        return df
    q_price = float(quote.get("price", 0.0) or 0.0)
    if not math.isfinite(q_price) or q_price <= 0:
        return df
    today_str = now_dt.strftime("%Y-%m-%d")
    can_append = now_dt.hour > 9 or (now_dt.hour == 9 and now_dt.minute >= 15)
    out = df.copy()
    out["date"] = out["date"].astype(str).str.slice(0, 10)
    out = out.sort_values("date").drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)
    last_date = str(out["date"].iloc[-1])

    open_p = float(quote.get("open_price") or q_price)
    if open_p <= 0 or not math.isfinite(open_p):
        open_p = q_price
    high_p = max(float(quote.get("high_price") or q_price), open_p, q_price)
    low_p = min(float(quote.get("low_price") or q_price), open_p, q_price)
    vol = max(0.0, float(quote.get("volume") or 0.0))

    if last_date < today_str and can_append:
        row = pd.DataFrame(
            [{"date": today_str, "open": open_p, "close": q_price, "high": high_p, "low": low_p, "volume": vol}]
        )
        out = pd.concat([out, row], ignore_index=True)
    elif last_date == today_str:
        idx = out.index[-1]
        out.loc[idx, "close"] = q_price
        out.loc[idx, "high"] = max(float(out.loc[idx, "high"]), high_p)
        out.loc[idx, "low"] = min(float(out.loc[idx, "low"]), low_p)
        if vol > 0:
            out.loc[idx, "volume"] = max(float(out.loc[idx, "volume"]), vol)
    return out


def normalize_weights_100(weights: Dict[str, float]) -> Dict[str, float]:
    clean = {k: round(max(0.0, float(v)), 1) for k, v in weights.items() if float(v) > 0.05}
    if not clean:
        return {DEFENSE_BANK: 100.0}
    diff = round(100.0 - sum(clean.values()), 1)
    if abs(diff) > 0.0:
        tgt = DEFENSE_BANK if DEFENSE_BANK in clean else max(clean, key=clean.get)
        clean[tgt] = round(max(0.0, clean[tgt] + diff), 1)
    return {k: v for k, v in clean.items() if v > 0.0}


def update_gold_shield(gold_df: pd.DataFrame, prev_cooldown: int = 0) -> Tuple[bool, int, str]:
    """
    黄金破位盾 (带 3 日冷却期，消灭 1 日往返闪跳摩擦):
      - 若 518880 < MA20 且 近5日跌幅 < -2.5%: 立即激活盾并重置冷却=3
      - 否则若上一交易日仍在冷却期内 (prev_cooldown > 0): 保持盾开启，冷却减 1
      - 否则: 正常 50%黄金 + 50%中行
    """
    ok, _ = validate_kline_df(gold_df)
    if not ok:
        return True, GOLD_SHIELD_COOLDOWN_DAYS, "黄金数据异常(保守切100%中行)"
    arr = pd.to_numeric(gold_df["close"], errors="coerce").values.astype(float)
    p = arr[-1]
    ma20 = float(np.mean(arr[-20:]))
    r5 = (p / arr[-6] - 1.0) * 100.0 if len(arr) >= 6 and arr[-6] > 0 else 0.0
    raw_brk = (p < ma20) and (r5 < -2.5)
    prev_cd = max(0, int(prev_cooldown or 0))
    if raw_brk:
        return True, GOLD_SHIELD_COOLDOWN_DAYS, f"已触发(黄金5日{r5:+.2f}%破MA20 · 锁定冷却{GOLD_SHIELD_COOLDOWN_DAYS}日)"
    if prev_cd > 0:
        return True, prev_cd - 1, f"冷却保护中(剩余{prev_cd - 1}日 · 维持100%中行)"
    return False, 0, f"正常(黄金MA20={(p/ma20-1)*100:+.2f}%, 5日{r5:+.2f}%)"


# ============================ 核心决策引擎 ============================
def evaluate_single_asset(
    code: str, df: pd.DataFrame, premium_pct: Optional[float] = None, is_held: bool = False
) -> dict:
    ok, reason = validate_kline_df(df)
    if not ok:
        return {
            "code": code,
            "name": ASSET_NAMES.get(code, code),
            "valid": False,
            "eligible": False,
            "status": f"数据拦截:{reason}",
        }

    closes = pd.to_numeric(df["close"], errors="coerce")
    arr = closes.values.astype(float)
    p = float(arr[-1])
    ema8 = float(closes.ewm(span=8, adjust=False).mean().iloc[-1])
    ema20 = float(closes.ewm(span=20, adjust=False).mean().iloc[-1])
    ma20 = float(closes.iloc[-20:].mean())
    is_bull = (p >= ema8) and (ema8 >= ema20) and (p >= ma20)

    er20 = calc_er(arr, ER_WINDOW)
    wls15, r2_15 = calc_wls_score(arr, WLS_WINDOW)
    score = wls15 * (0.5 + er20)

    qdii_blocked = False
    qdii_note = ""
    if code in QDII_CODES:
        base_limit = QDII_PREMIUM_LIMITS.get(code, QDII_PREMIUM_LIMIT)
        limit = base_limit + (QDII_HOLD_BUFFER if is_held else 0.0)
        lim_tag = f"持仓上限{limit:.0f}%" if is_held else f"上限{limit:.0f}%"
        if premium_pct is not None and math.isfinite(premium_pct):
            if premium_pct > limit:
                qdii_blocked = True
                qdii_note = f"溢价{premium_pct:+.1f}%>{lim_tag}"
            else:
                qdii_note = f"溢价{premium_pct:+.1f}%/{lim_tag}"
        else:
            qdii_note = "IOPV暂不可用"

    eligible = is_bull and (er20 >= ER_FLOOR) and (score > 0.0) and (not qdii_blocked)
    if eligible:
        status = "入选候选"
    elif qdii_blocked:
        status = f"高溢价拦截({premium_pct:+.1f}%)"
    elif not is_bull:
        status = "非多头"
    elif er20 < ER_FLOOR:
        status = f"ER不足({er20:.2f})"
    else:
        status = f"斜率转负({wls15*100:+.2f}%)"

    return {
        "code": code,
        "name": ASSET_NAMES.get(code, code),
        "valid": True,
        "eligible": eligible,
        "price": p,
        "is_bull": is_bull,
        "er20": er20,
        "wls15": wls15,
        "r2_15": r2_15,
        "score": score,
        "premium_pct": premium_pct,
        "qdii_note": qdii_note,
        "status": status,
    }


def build_stage_desc(target_weights: Dict[str, float], picked_codes: List[str], gold_shield: bool, k_slots: int) -> str:
    if len(picked_codes) == k_slots and picked_codes:
        picks = " + ".join(f"{c} {ASSET_NAMES.get(c, c)}" for c in picked_codes)
        return f"🚀 {'单槽100%' if k_slots == 1 else f'{k_slots}槽等权'}进攻 ({picks})"
    if picked_codes:
        picks = " + ".join(f"{c} {ASSET_NAMES.get(c, c)}" for c in picked_codes)
        shield_tag = "中行盾" if gold_shield else "黄金+中行防守"
        return f"⚖️ 半仓进攻+半仓防守 ({picks} | {shield_tag})"
    if gold_shield:
        return "🛡️ 黄金破位盾 (100% 中国银行避险)"
    return "🛡️ 空仓防守态 (50% 黄金ETF + 50% 中国银行)"


def compute_decision(
    dfs: Dict[str, pd.DataFrame],
    premiums: Optional[Dict[str, Optional[float]]] = None,
    k_slots: int = DEFAULT_SLOTS,
    prev_gold_cooldown: int = 0,
    held_codes: Optional[set] = None,
) -> dict:
    premiums = premiums or {}
    held_set = set(held_codes or ())
    evaluations = []
    warnings_list: List[str] = []

    for code in ATTACK_POOL:
        ev = evaluate_single_asset(
            code, dfs.get(code, pd.DataFrame()), premium_pct=premiums.get(code), is_held=(code in held_set)
        )
        evaluations.append(ev)
        if not ev["valid"]:
            warnings_list.append(f"{code} {ev['name']}: {ev['status']}")
        elif code in QDII_CODES and ev["qdii_note"] == "IOPV暂不可用":
            warnings_list.append(f"{code} {ev['name']}: IOPV暂不可用(已放行，请人工核查场内溢价)")

    k = max(1, int(k_slots))
    eligible_list = sorted([e for e in evaluations if e["eligible"]], key=lambda x: x["score"], reverse=True)
    picked = eligible_list[:k]

    raw_weights: Dict[str, float] = {}
    slot_w = 100.0 / float(k)
    for e in picked:
        raw_weights[e["code"]] = slot_w

    gold_shield, next_cooldown, shield_desc = update_gold_shield(
        dfs.get(DEFENSE_GOLD, pd.DataFrame()), prev_cooldown=prev_gold_cooldown
    )

    def_budget = max(0.0, 100.0 - sum(raw_weights.values()))
    if def_budget > 0.05:
        if gold_shield:
            raw_weights[DEFENSE_BANK] = raw_weights.get(DEFENSE_BANK, 0.0) + def_budget
        else:
            raw_weights[DEFENSE_GOLD] = raw_weights.get(DEFENSE_GOLD, 0.0) + def_budget * 0.5
            raw_weights[DEFENSE_BANK] = raw_weights.get(DEFENSE_BANK, 0.0) + def_budget * 0.5

    target_weights = normalize_weights_100(raw_weights)
    picked_codes = [e["code"] for e in picked]
    ranked = sorted(evaluations, key=lambda x: (x["eligible"], x["valid"], x.get("score", -999.0)), reverse=True)
    stage_desc = build_stage_desc(target_weights, picked_codes, gold_shield, k)

    return {
        "status": "SUCCESS",
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "k_slots": k,
        "target_weights": target_weights,
        "picked_codes": picked_codes,
        "stage_desc": stage_desc,
        "gold_shield": gold_shield,
        "next_gold_cooldown": next_cooldown,
        "shield_desc": shield_desc,
        "ranked": ranked,
        "warnings": warnings_list,
    }


def compute_lot_orders(target_weights: Dict[str, float], prices: Dict[str, float], total_cash: float) -> Tuple[List[dict], float]:
    """按 100 股整手换算真实下单建议，返回 (orders, remaining_cash)。"""
    orders = []
    spent = 0.0
    for code, w_pct in sorted(target_weights.items(), key=lambda x: -x[1]):
        px = float(prices.get(code, 0.0) or 0.0)
        budget = total_cash * (w_pct / 100.0)
        if px <= 0:
            orders.append(
                {"code": code, "name": ASSET_NAMES.get(code, code), "w_pct": w_pct, "price": 0.0, "lots": 0, "shares": 0, "est_amt": 0.0}
            )
            continue
        lot_cost = px * 100.0
        lots = int(budget // lot_cost)
        est_amt = lots * lot_cost
        spent += est_amt
        orders.append(
            {
                "code": code,
                "name": ASSET_NAMES.get(code, code),
                "w_pct": w_pct,
                "price": px,
                "lots": lots,
                "shares": lots * 100,
                "est_amt": est_amt,
            }
        )
    return orders, max(0.0, total_cash - spent)


# ============================ 行情与状态存储 ============================
def make_session() -> requests.Session:
    sess = requests.Session()
    sess.trust_env = False
    sess.headers.update(
        {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Referer": "https://finance.sina.com.cn/"}
    )
    return sess


def fetch_kline_dual_source(code: str, sess: requests.Session, count: int = 80) -> pd.DataFrame:
    m = get_market_prefix(code)
    sina_url = (
        f"https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
        f"CN_MarketData.getKLineData?symbol={m}{code}&scale=240&ma=no&datalen={count}"
    )
    for _ in range(2):
        try:
            data = sess.get(sina_url, timeout=6).json()
            if isinstance(data, list) and data:
                return pd.DataFrame(
                    [
                        {
                            "date": str(x["day"]),
                            "open": float(x["open"]),
                            "close": float(x["close"]),
                            "high": float(x["high"]),
                            "low": float(x["low"]),
                            "volume": float(x.get("volume", 0.0)),
                        }
                        for x in data
                    ]
                ).sort_values("date").reset_index(drop=True)
        except Exception:
            time.sleep(0.2)

    tx_url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={m}{code},day,,,{count},qfq"
    try:
        res = sess.get(tx_url, timeout=6).json()
        raw = res.get("data", {}).get(f"{m}{code}", {})
        k_data = raw.get("qfqday") or raw.get("day", [])
        if k_data:
            return pd.DataFrame(
                [
                    {
                        "date": str(x[0]),
                        "open": float(x[1]),
                        "close": float(x[2]),
                        "high": float(x[3]),
                        "low": float(x[4]),
                        "volume": float(x[5]) if len(x) > 5 else 0.0,
                    }
                    for x in k_data
                ]
            ).sort_values("date").reset_index(drop=True)
    except Exception:
        pass
    return pd.DataFrame()


def fetch_batch_quotes(codes: List[str], sess: requests.Session) -> Tuple[Dict[str, dict], Dict[str, Optional[float]]]:
    quotes: Dict[str, dict] = {}
    premiums: Dict[str, Optional[float]] = {}
    q_syms = ",".join(f"{get_market_prefix(c)}{c}" for c in codes)
    try:
        resp = sess.get(f"http://qt.gtimg.cn/q={q_syms}", timeout=6)
        resp.encoding = "gbk"
        for line in resp.text.strip().splitlines():
            if '="' not in line:
                continue
            p = line.split('="')[1].split("~")
            if len(p) < 35:
                continue
            code = str(p[2]).strip()
            price = float(p[3]) if p[3] else 0.0
            open_p = float(p[5]) if p[5] else price
            vol = float(p[6]) if p[6] else 0.0
            high_p = float(p[33]) if p[33] else max(price, open_p)
            low_p = float(p[34]) if p[34] else min(price, open_p)
            quotes[code] = {"price": price, "open_price": open_p, "high_price": high_p, "low_price": low_p, "volume": vol}
            prem: Optional[float] = None
            if code in QDII_CODES and price > 0 and len(p) > 78:
                # 优先用官方 IOPV(f78) 现算，与同花顺 iFinD 一致
                try:
                    iopv = float(p[78])
                    if 0.2 * price <= iopv <= 3.0 * price:
                        prem = (price / iopv - 1.0) * 100.0
                except Exception:
                    prem = None
                if prem is None:
                    try:
                        f77 = float(p[77])
                        if -40.0 <= f77 <= 100.0:
                            prem = f77
                    except Exception:
                        prem = None
            premiums[code] = prem
    except Exception:
        pass
    return quotes, premiums


def load_state(path: str = STATE_FILE) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            print(f"⚠️ [科创-银行状态告警] {path} 非 JSON 对象，已忽略。")
            return {}
        return data
    except Exception as e:
        print(f"⚠️ [科创-银行状态告警] 读取 {path} 失败: {e}")
        return {}


def save_state(state_data: dict, path: str = STATE_FILE) -> None:
    tmp_path = path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(state_data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception as e:
        print(f"⚠️ [科创-银行状态告警] 原子写入 {path} 失败: {e}")


def load_cooldown_state(path: str = STATE_FILE) -> Tuple[int, str]:
    data = load_state(path)
    cd = max(0, int(data.get("gold_cooldown", 0) or 0))
    last_dt = str(data.get("cooldown_date") or data.get("last_date") or "")
    return cd, last_dt


def save_cooldown_state(cooldown: int, date_str: str, path: str = STATE_FILE) -> None:
    data = load_state(path)
    data["gold_cooldown"] = int(cooldown)
    data["cooldown_date"] = date_str
    data["last_date"] = date_str
    save_state(data, path)


def format_report(
    decision: dict,
    prices: Dict[str, float],
    total_cash: float = 50000.0,
    prev_weights: Optional[Dict[str, float]] = None,
) -> str:
    mode_tag = "单槽100%" if decision["k_slots"] == 1 else f"{decision['k_slots']}槽等权"
    now_h = datetime.now().hour
    period_desc = "早盘 09:26 集合竞价速查 (⚠️观察窗口·14:54最终定型)" if now_h < 12 else "尾盘 14:54 最终实操定型"
    lines = [
        f"👑 **科创-银行轮动 · 极简 D 版 ({mode_tag})**",
        f"⏱ `{decision['timestamp']}` | {period_desc}",
        f"⚔️ 核心 9 矛 + 2 防守 | `WLS15×(0.5+ER20)` | `ER≥{ER_FLOOR:.2f}`",
        f"🛡 黄金破位盾：{decision['shield_desc']}",
        "",
    ]

    # 对比上一状态计算今日买卖明细（绿色加粗=卖出/减仓，红色加粗=买入/加仓）
    old_w = prev_weights if prev_weights is not None else decision.get("prev_weights")
    new_w = decision.get("target_weights") or {}
    bought_codes = set()
    if isinstance(old_w, dict) and old_w:
        all_codes = list(dict.fromkeys(list(old_w.keys()) + list(new_w.keys())))
        sells, buys = [], []
        for c in all_codes:
            wo = float(old_w.get(c, 0.0) or 0.0)
            wn = float(new_w.get(c, 0.0) or 0.0)
            name = ASSET_NAMES.get(c) or ("农业银行" if c == "601288" else c)
            if wn < wo - 0.05:
                act = "全部卖出" if wn <= 0.05 else f"减仓 {wo - wn:.1f}%"
                sells.append(
                    f"• **卖出**：<font color=\"green\">**{c} {name}**</font>（{act}，`{wo:.1f}%` → `{wn:.1f}%`）"
                )
            elif wn > wo + 0.05:
                act = "新买入" if wo <= 0.05 else f"加仓 {wn - wo:.1f}%"
                bought_codes.add(c)
                buys.append(
                    f"• **买入**：<font color=\"red\">**{c} {name}**</font>（{act}，`{wo:.1f}%` → `{wn:.1f}%`）"
                )
        lines.append("**🚦 今日调仓指令**")
        if sells or buys:
            lines.extend(sells)
            lines.extend(buys)
        else:
            lines.append("• 🛡️ **【维持原仓位，无需买卖】**")
        lines.append("")

    lines.append(f"**📌 今日目标仓位与整手参考（本金 `{total_cash:,.0f}` 元）**")
    orders, rem = compute_lot_orders(new_w, prices, total_cash)
    for o in orders:
        if (not old_w) or (o["code"] in bought_codes):
            label = f"<font color=\"red\">**{o['code']} {o['name']}**</font>"
        else:
            label = f"**{o['code']} {o['name']}**（续持）"
        lines.append(
            f"• {label}：**`{o['w_pct']:.1f}%`** "
            f"| 现价 `{o['price']:.3f}` → 约 **`{o['shares']} 股`**（`{o['lots']} 手`，约 `{o['est_amt']:,.0f} 元`）"
        )
    lines.append(f"• 预计剩余零头现金：`{rem:,.0f} 元`")

    lines.append("")
    lines.append("**📊 核心 9 矛实时打分榜**")
    for ev in decision["ranked"]:
        if not ev["valid"]:
            lines.append(f"• `{ev['code']}` {ev['name']} | ⚠️ {ev['status']}")
            continue
        note = f" | {ev['qdii_note']}" if ev["qdii_note"] else ""
        lines.append(
            f"• `{ev['code']}` {ev['name']} | 综合 `{ev['score']*100:+6.2f}%` "
            f"(年化 `{ev['wls15']*100:+6.2f}%` · ER `{ev['er20']:.3f}`{note}) | {ev['status']}"
        )

    if decision["warnings"]:
        lines.append("")
        lines.append("**⚠️ 运行告警**")
        for w in decision["warnings"]:
            lines.append(f"• {w}")

    return "\n".join(lines)


# ============================ 统一兼容推送类 ============================
class StarBankOmniV59Notifier:
    """兼容原 V5.9 外部调用接口的极简 D 版执行器。"""

    def __init__(self, webhook_url: Optional[str] = None, slots: int = DEFAULT_SLOTS, cash: float = 50000.0):
        self.webhook_url = (webhook_url or CHINEXT_BANK_WEBHOOK).strip()
        self.slots = max(1, int(slots))
        self.cash = float(cash)
        self.session = make_session()
        self.cache_path = CACHE_FILE
        self.state_path = STATE_FILE
        self._last_prices: Dict[str, float] = {}

    def calculate_strategy_signal(self, persist: bool = True) -> dict:
        now_dt = datetime.now()
        today_str = now_dt.strftime("%Y-%m-%d")
        quotes, premiums = fetch_batch_quotes(ALL_CODES, self.session)

        dfs: Dict[str, pd.DataFrame] = {}
        prices: Dict[str, float] = {}
        for code in ALL_CODES:
            df = fetch_kline_dual_source(code, self.session, count=80)
            if not df.empty:
                df = stitch_realtime_bar(df, quotes.get(code), now_dt)
                prices[code] = float(df["close"].iloc[-1])
            elif quotes.get(code):
                prices[code] = float(quotes[code]["price"])
            dfs[code] = df
        self._last_prices = prices

        prev_state = load_state(self.state_path)
        prev_weights = prev_state.get("target_weights", {}) if isinstance(prev_state, dict) else {}
        held_codes = {str(c) for c, w in prev_weights.items() if float(w or 0.0) > 0.0}
        prev_cd, last_dt = load_cooldown_state(self.state_path)
        # 同一交易日早盘/尾盘重复计算时不重复扣减冷却天数
        effective_prev_cd = prev_cd if last_dt != today_str else max(0, prev_cd)
        decision = compute_decision(
            dfs, premiums=premiums, k_slots=self.slots, prev_gold_cooldown=effective_prev_cd, held_codes=held_codes
        )
        decision["prices"] = prices
        decision["prev_weights"] = prev_weights
        assert abs(sum(decision["target_weights"].values()) - 100.0) < 1e-6

        if persist:
            state = load_state(self.state_path)
            state.update(
                {
                    "last_update": decision["timestamp"],
                    "stage_desc": decision["stage_desc"],
                    "exec_code": decision["picked_codes"][0] if decision["picked_codes"] else DEFENSE_BANK,
                    "target_weights": decision["target_weights"],
                }
            )
            if last_dt != today_str or decision["gold_shield"]:
                state["gold_cooldown"] = int(decision["next_gold_cooldown"])
                state["cooldown_date"] = today_str
                state["last_date"] = today_str
            save_state(state, self.state_path)

        return decision

    def format_markdown_card(self, decision: dict) -> str:
        prices = decision.get("prices") or self._last_prices
        return format_report(decision, prices, total_cash=self.cash)

    def send_wecom_notification(self, card_md: str) -> bool:
        """优先通过 feishu_push_helper 推送飞书卡片，未配置时回退直接 Webhook / 企业微信。"""
        try:
            from feishu_push_helper import send_feishu_card

            if send_feishu_card("chinext_bank", "🏦 科创-银行轮动 · 极简 D 版 (5万专属)", card_md, "科创-银行轮动"):
                return True
        except Exception as e:
            print(f"[!] 飞书 helper 推送异常: {e}")

        # 兜底：直接读取环境变量飞书 Webhook
        feishu_wh = (os.environ.get("CHINEXT_BANK_FEISHU_WEBHOOK") or os.environ.get("FEISHU_WEBHOOK") or "").strip()
        feishu_sec = (os.environ.get("CHINEXT_BANK_FEISHU_SECRET") or os.environ.get("FEISHU_SECRET") or "").strip()
        if feishu_wh:
            payload = {"msg_type": "text", "content": {"text": card_md}}
            if feishu_sec:
                ts = str(int(time.time()))
                sign = base64.b64encode(
                    hmac.new(f"{ts}\n{feishu_sec}".encode("utf-8"), b"", digestmod=hashlib.sha256).digest()
                ).decode("utf-8")
                payload["timestamp"] = ts
                payload["sign"] = sign
            try:
                resp = self.session.post(feishu_wh, json=payload, timeout=10)
                body = resp.json() if "application/json" in resp.headers.get("content-type", "") else {}
                if resp.status_code == 200 and body.get("code", body.get("StatusCode", 0)) == 0:
                    print("✅ 飞书直连推送成功！")
                    return True
            except Exception as e:
                print(f"[!] 飞书直连推送异常: {e}")

        if not self.webhook_url or "YOUR_KEY" in self.webhook_url:
            print("[!] Webhook 未配置或无效，跳过推送")
            return False

        payload = {"msgtype": "markdown", "markdown": {"content": card_md}}
        try:
            resp = self.session.post(self.webhook_url, json=payload, timeout=10)
            res_json = resp.json()
            if res_json.get("errcode") == 0:
                print("✅ 企业微信消息推送成功！")
                return True
            print(f"[-] 推送失败: {res_json}")
            return False
        except Exception as e:
            print(f"[!] 推送网络异常: {e}")
            return False

    def run(self, send_push: bool = False, force_push: bool = False, dry_run: bool = False):
        print("=" * 80)
        print("👑 正在执行【科创-银行轮动 · 极简 D 版 (5万元小资金专属)】决策雷达...")
        print("=" * 80)

        now_dt = datetime.now()
        is_morning = now_dt.hour < 12
        now_h, now_m = now_dt.hour, now_dt.minute

        is_force_trade = "--force-trade-day" in sys.argv or os.environ.get("FORCE_TRADE_DAY")
        if not is_force_trade and not dry_run:
            try:
                from trade_day_guard import is_trade_day

                trading, reason = is_trade_day()
                if not trading:
                    print(f"🛑 [科创-银行策略·休市熔断] 今日非 A 股交易日: {reason}，跳过计算与推送！")
                    return
            except Exception as e:
                print(f"⚠️ [交易日守卫检测警告] {e}")

        is_force = force_push or "--force" in sys.argv or "-f" in sys.argv or dry_run
        if not is_force:
            if is_morning and not (now_h == 9 and now_m >= 15):
                print(f"🛑 [早盘窗口硬守卫拦截] 当前时间 {now_dt.strftime('%H:%M:%S')} 非 09:15~09:59 早盘窗口，拒绝发射！")
                return
            if not is_morning and not ((now_h == 14 and now_m >= 35) or (now_h == 15 and now_m <= 10)):
                print(f"🛑 [尾盘窗口硬守卫拦截] 当前时间 {now_dt.strftime('%H:%M:%S')} 非 14:35~15:10 尾盘决策窗口，拒绝发射！")
                return

        decision = self.calculate_strategy_signal(persist=not dry_run)
        card_md = self.format_markdown_card(decision)
        print("\n" + card_md + "\n")

        if dry_run:
            print("💡 [Dry-run 演练模式] 不写入状态且不执行实际推送。")
            return

        if not send_push:
            print("💡 [本地计算模式] 未附加 --push，仅在控制台输出卡片，不发送网络推送。")
            return

        period_tag = "MORNING_0926" if is_morning else "AFTERNOON_1454"
        summary_str = f"{period_tag}_{decision['target_weights']}_{decision['stage_desc']}_{now_dt.strftime('%Y-%m-%d')}"
        curr_hash = hashlib.md5(summary_str.encode("utf-8")).hexdigest()

        if not force_push and os.path.exists(self.cache_path):
            try:
                with open(self.cache_path, "r", encoding="utf-8") as f:
                    cache_data = json.load(f)
                    if cache_data.get("hash") == curr_hash:
                        print("ℹ️ 检测到今日同窗口相同信号已成功推送，跳过重复通知 (使用 --force 可强制触发)")
                        return
            except Exception:
                pass

        success = self.send_wecom_notification(card_md)
        if success:
            try:
                with open(self.cache_path, "w", encoding="utf-8") as f:
                    json.dump({"hash": curr_hash, "timestamp": now_dt.strftime("%Y-%m-%d %H:%M:%S")}, f, indent=2)
            except Exception:
                pass


StarBankOmniV58Notifier = StarBankOmniV59Notifier


def main():
    parser = argparse.ArgumentParser(description="科创-银行轮动 · 极简 D 版 (5万元小资金专属)")
    parser.add_argument("--push", action="store_true", help="执行飞书/企业微信推送")
    parser.add_argument("--force", "-f", action="store_true", help="忽略重复推送缓存限制与时间窗口硬锁")
    parser.add_argument("--force-trade-day", action="store_true", help="忽略交易日检查")
    parser.add_argument("--dry-run", action="store_true", help="仅计算并打印卡片，不写状态、不发送网络请求")
    parser.add_argument("--slots", type=int, default=DEFAULT_SLOTS, choices=[1, 2], help="1=极简D单槽100%, 2=简化C双槽50%")
    parser.add_argument("--cash", type=float, default=50000.0, help="参考总本金(元)，用于换算整手股数")
    args = parser.parse_args()

    notifier = StarBankOmniV59Notifier(slots=args.slots, cash=args.cash)
    notifier.run(send_push=(args.push or args.force), force_push=args.force, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
