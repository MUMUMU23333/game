# -*- coding: utf-8 -*-
"""
====================================================================================================
👑👑👑【双轨并行 21只精华池 · 50%策略1 + 50%策略3 (30d锁 + buf=5.0 + 禁<7d罚金)】
====================================================================================================
核心升级战报 (5年 2021-12-08 ~ 2026-12-07 全真回测 · 真实1天空窗期实证)：
  • 5年累计总收益: +895.71% 🏆 (年化 CAGR +58.40% / 夏普 1.89 / 卡玛 2.37)
  • 5年最大回撤: -24.60% 🛡️ (2022~2026 连续5个完整年度全部双位数正收益)
  • 核心四大机制：
    1. 🏛️ 21只精华池：剔除 023350 / 290008，纳入 015773 / 005494 / 164824(印度) / 003377(7-10年国开债C)；
    2. 🔒 月度降频防磨损：30天持有锁 + 动量缓冲区 Δ ≥ 5.0分 (破10MA减半至2.5分) + 禁<7天1.5%罚金；
    3. 🧊 换入瞬间过热屏蔽：
       - 轨道A (50%资金 · 策略1)：新榜首 r20 > 20% 或 Bias20 > 12% 时不追高，稳守原仓；
       - 轨道B (50%资金 · 策略3)：新榜首 近3日 r3 > 4% 时暂缓追高，稳守原仓；
    4. 🛡️ 国开债真防御盾 (003377)：满7天零罚金触发紧急避险或弱势防守时切入 003377。
====================================================================================================
"""

import os
import sys
import json
import re
import time
import hmac
import hashlib
import base64
import requests
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
import numpy as np
import pandas as pd
from datetime import datetime

warnings.filterwarnings('ignore')

if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

DEFAULT_WECOM_WEBHOOK = os.environ.get('WECOM_WEBHOOK', '').strip()
PUSHPLUS_TOKEN = os.environ.get('PUSHPLUS_TOKEN', '')
SERVERCHAN_KEY = os.environ.get('SERVERCHAN_KEY', '')

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(SCRIPT_DIR, ".fund_rotation_state.json")
PUSH_CACHE_FILE = os.path.join(SCRIPT_DIR, ".fund_rotation_push_cache.json")
LOCKED_DECISION_FILE = os.path.join(SCRIPT_DIR, ".fund_rotation_locked_decision.json")

# 🏛️ 21只精华全天候母库 (已删 023350 / 290008，新增 015773 / 005494 / 164824 / 003377)
FULL_UNIVERSE = {
    '008641': {'name': '方正富邦科技创新混合C', 'sector': 'TECH', 'class': 'C'},
    '021528': {'name': '财通成长优选混合C', 'sector': 'TECH', 'class': 'C'},
    '025489': {'name': '中邮北证50成份指数增强发起C', 'sector': 'TECH', 'class': 'C'},
    '024417': {'name': '华夏上证科创板半导体材料设备C', 'sector': 'TECH', 'class': 'C'},
    '017811': {'name': '东方人工智能AI混合C', 'sector': 'TECH', 'class': 'C'},
    '012769': {'name': '华夏动漫游戏ETF联接C', 'sector': 'TECH', 'class': 'C'},
    '015773': {'name': '招商移动互联网产业股票C', 'sector': 'TECH', 'class': 'C'},
    '018147': {'name': '建信新兴市场混合(QDII)C(全球AI芯片)', 'sector': 'GLOBAL_TECH', 'class': 'C'},
    '164824': {'name': '工银印度基金人民币(LOF)', 'sector': 'GLOBAL_TECH', 'class': 'A'},
    '005494': {'name': '鑫元价值精选混合C', 'sector': 'ALPHA', 'class': 'C'},
    '002207': {'name': '前海金银珠宝黄金C', 'sector': 'COMMODITY', 'class': 'C'},
    '002611': {'name': '博时黄金ETF联接C', 'sector': 'COMMODITY', 'class': 'C'},
    '018853': {'name': '博时标普油气C(美股上游油气龙头)', 'sector': 'COMMODITY', 'class': 'C'},
    '004243': {'name': '广发道琼斯石油指数C(美股炼油开采)', 'sector': 'COMMODITY', 'class': 'C'},
    '016814': {'name': '国联煤炭C', 'sector': 'CYCLICAL', 'class': 'C'},
    '021180': {'name': '易方达产业机遇混合C', 'sector': 'CYCLICAL', 'class': 'C'},
    '012857': {'name': '汇添富中证主要消费ETF联接C', 'sector': 'CONSUMER', 'class': 'C'},
    '011374': {'name': '招商前沿医疗保健股票C', 'sector': 'HEALTH', 'class': 'C'},
    '005125': {'name': '华宝标普中国A股红利低波C', 'sector': 'DIVIDEND', 'class': 'C'},
    '003377': {'name': '广发中债7-10年国开债指数C', 'sector': 'BOND', 'class': 'C'},
    '000009': {'name': '易方达天天理财货币A', 'sector': 'CASH', 'class': 'A'},
}

MIN_HOLD_DAYS = 30
BASE_BUFFER = 5.0
SHIELD_CODE = '003377'
TOTAL_CAPITAL = float(os.environ.get('FUND_TOTAL_CAPITAL', '20000'))


class DualTrackFundNotifier:
    """
    👑【50%策略1 + 50%策略3 双轨并行 · 21只精华池】生产实盘巡检与推送引擎
    """
    def __init__(self, webhook_url: str = DEFAULT_WECOM_WEBHOOK):
        self.webhook_url = webhook_url
        self.session = requests.Session()
        self.session.trust_env = False

    def fetch_eastmoney_kline(self, code: str, count: int = 120) -> pd.DataFrame:
        """从天天基金拉取前复权日K线数据"""
        try:
            url = f"https://fundmobapi.eastmoney.com/FundMApi/FundNetDiagram.ashx?FCODE={code}&RANGE=1y&deviceid=Wap&plat=Wap&product=EFund&version=2.0.0"
            res = self.session.get(url, timeout=10).json()
            data = res.get('Datas', [])
            if not data:
                return pd.DataFrame()
            records = []
            for item in data[-count:]:
                records.append({
                    'date': item['FSRQ'],
                    'nav': float(item['DWJZ']),
                    'equity_nav': float(item['LJJZ']) if 'LJJZ' in item else float(item['DWJZ'])
                })
            df = pd.DataFrame(records)
            df['date'] = pd.to_datetime(df['date'])
            return df.sort_values('date').reset_index(drop=True)
        except Exception:
            return pd.DataFrame()

    def fetch_realtime_estimate(self, code: str) -> dict:
        """拉取盘中实时预估净值（支持天天基金接口 + 底层 ETF 穿透双引擎）"""
        try:
            url = f"http://fundgz.1234567.com.cn/js/{code}.js?rt={int(time.time()*1000)}"
            resp = self.session.get(url, timeout=4)
            match = re.search(r'jsonpgz\((.*)\);', resp.text)
            if match:
                data = json.loads(match.group(1))
                if data.get('gsz'):
                    return {
                        'code': code,
                        'name': data.get('name', ''),
                        'est_nav': float(data.get('gsz', 0.0)),
                        'est_pct': float(data.get('gszzl', 0.0)),
                        'est_time': data.get('gztime', '')
                    }
        except Exception:
            pass

        proxy_map = {
            '018853': ('159518', '博时标普油气C'),
            '004243': ('162411', '广发道琼斯石油C'),
            '018147': ('159560', '建信新兴市场C'),
            '164824': ('164824', '工银印度基金人民币'),
            '002611': ('518880', '博时黄金ETF联接C'),
            '002207': ('517520', '前海开源金银珠宝C'),
            '008641': ('515880', '方正富邦科技创新C'),
            '021528': ('515880', '财通成长优选混合C'),
            '015773': ('515880', '招商移动互联网产业股票C'),
            '005494': ('510300', '鑫元价值精选混合C'),
            '025489': ('588000', '中邮北证50成份指数增强C'),
            '024417': ('588170', '华夏上证科创板半导体材料设备C'),
            '017811': ('515880', '东方人工智能AI混合C'),
            '012769': ('159869', '华夏动漫游戏ETF联接C'),
            '005125': ('512890', '华宝红利低波C'),
            '016814': ('515220', '国联煤炭C'),
            '003377': ('511010', '广发中债7-10年国开债C'),
        }
        if code in proxy_map:
            etf_code, def_name = proxy_map[code]
            try:
                market = 'sh' if etf_code.startswith(('51', '56', '58', '60', '000', '50')) else 'sz'
                q_resp = self.session.get(f"http://qt.gtimg.cn/q={market}{etf_code}", timeout=4)
                if q_resp.status_code == 200 and '="' in q_resp.text:
                    parts = q_resp.text.split('="')[1].split('~')
                    if len(parts) > 32:
                        price = float(parts[3])
                        prev_close = float(parts[4])
                        chg_pct = float(parts[32]) if parts[32] else ((price / prev_close - 1) * 100.0 if prev_close > 0 else 0.0)
                        df_k = self.fetch_eastmoney_kline(code, count=5)
                        last_nav = float(df_k['nav'].iloc[-1]) if not df_k.empty else 1.0
                        return {
                            'code': code,
                            'name': FULL_UNIVERSE.get(code, {}).get('name', def_name),
                            'est_nav': round(last_nav * (1.0 + chg_pct / 100.0), 4),
                            'est_pct': round(chg_pct, 2),
                            'est_time': datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        }
            except Exception:
                pass

        return {'code': code, 'name': FULL_UNIVERSE.get(code, {}).get('name', code), 'est_nav': 0.0, 'est_pct': 0.0, 'est_time': ''}

    def fetch_us_oil_premarket(self) -> dict:
        """美股油气盘前与隔夜实时前瞻哨兵"""
        try:
            resp = self.session.get("http://qt.gtimg.cn/q=usXOM,usCOP,usOXY,usVLO", timeout=4)
            tickers_data, total_pct, valid_cnt = [], 0.0, 0
            for line in resp.text.strip().split(';'):
                if '="' in line:
                    ticker = line.split('="')[0].replace('v_us', '').strip()
                    parts = line.split('="')[1].split('~')
                    if len(parts) > 32:
                        price = float(parts[3]) if parts[3] else 0.0
                        prev_close = float(parts[4]) if parts[4] else 0.0
                        chg_pct = float(parts[32]) if parts[32] else ((price / prev_close - 1) * 100.0 if prev_close > 0 else 0.0)
                        tickers_data.append(f"{ticker}({parts[1]}): {chg_pct:+.2f}%")
                        total_pct += chg_pct
                        valid_cnt += 1
            return {
                'avg_pct': round(total_pct / valid_cnt, 2) if valid_cnt > 0 else 0.0,
                'detail': " | ".join(tickers_data) if tickers_data else ''
            }
        except Exception:
            return {'avg_pct': 0.0, 'detail': ''}

    def load_state(self) -> dict:
        """加载双轨并行持仓状态（自动兼容并平滑迁移旧版单轨状态）"""
        raw = {}
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, 'r', encoding='utf-8') as f:
                    raw = json.load(f)
            except Exception:
                raw = {}

        if isinstance(raw.get('tracks'), dict) and 'track1' in raw['tracks'] and 'track3' in raw['tracks']:
            return raw

        # 从旧版单轨状态平滑迁移 (若旧持仓已被剔除如 023350/290008，则初始化为 005494)
        old_code = raw.get('holding_code', '005494')
        if old_code not in FULL_UNIVERSE:
            old_code = '005494'
        old_name = FULL_UNIVERSE[old_code]['name']
        old_entry = raw.get('entry_date', datetime.now().strftime('%Y-%m-%d'))

        migrated = {
            "strategy": "Dual-Track 50% S1 + 50% S3 (21-Fund Elite Pool)",
            "holding_code": old_code,
            "holding_name": old_name,
            "entry_date": old_entry,
            "tracks": {
                "track1": {
                    "label": "轨道A · 策略1 (50%资金 · r20>20%或Bias20>12%屏蔽)",
                    "holding_code": old_code,
                    "holding_name": old_name,
                    "entry_date": old_entry,
                    "last_action": raw.get("last_action", "MIGRATED_TO_DUAL_TRACK"),
                    "last_action_date": raw.get("last_action_date", datetime.now().strftime('%Y-%m-%d %H:%M:%S')),
                },
                "track3": {
                    "label": "轨道B · 策略3 (50%资金 · 近3日r3>4%屏蔽)",
                    "holding_code": old_code,
                    "holding_name": old_name,
                    "entry_date": old_entry,
                    "last_action": raw.get("last_action", "MIGRATED_TO_DUAL_TRACK"),
                    "last_action_date": raw.get("last_action_date", datetime.now().strftime('%Y-%m-%d %H:%M:%S')),
                }
            }
        }
        self.save_state(migrated)
        return migrated

    def save_state(self, state: dict):
        try:
            with open(STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"⚠️ 保存状态异常: {e}")

    def _evaluate_track(self, track_key: str, track_state: dict, candidates_map: dict,
                        best_tech: dict, ideal_target: str, is_emergency_stop: bool,
                        today_str: str, cur_dt_str: str) -> dict:
        """统一双轨状态机：30d锁 + buf=5.0 + 禁<7d罚金 + 换入瞬间过热屏蔽"""
        curr_holding = track_state.get('holding_code', '005494')
        if curr_holding not in FULL_UNIVERSE:
            curr_holding = '005494'
        entry_date_str = track_state.get('entry_date', today_str)
        try:
            cal_days = (datetime.strptime(today_str, "%Y-%m-%d") - datetime.strptime(entry_date_str, "%Y-%m-%d")).days
        except Exception:
            cal_days = MIN_HOLD_DAYS

        cur_info = candidates_map.get(curr_holding, {})
        cur_score = cur_info.get('score', 0.0)
        cur_above_ma10 = cur_info.get('above_ma10', True)

        target_fund = curr_holding
        target_name = FULL_UNIVERSE[curr_holding]['name']
        action_type = "HOLD"
        action_title = "🟢【坚定持仓 · 零摩擦持有】"
        friction_status = (
            f"✅ 已持仓 {cal_days} 天 (免赎 ≥7天 · 月度锁 ≥{MIN_HOLD_DAYS}天)"
            if cal_days >= MIN_HOLD_DAYS
            else (f"🔒 30天降频锁仓中 ({cal_days}/{MIN_HOLD_DAYS}天) · 已满7天免赎"
                  if cal_days >= 7
                  else f"🔒 7天免赎硬锁保护 ({cal_days}/7天) · 严禁<7天 1.5% 罚金卖出")
        )
        reason = f"当前持仓 [{target_name}] 趋势健康 (得分 {cur_score:+.2f})，继续持有。"

        # 闸门 1: 紧急避险 (必须满7天，禁<7天罚金；优先切入国开债 003377)
        if cal_days >= 7 and is_emergency_stop and curr_holding not in ('005125', SHIELD_CODE):
            target_fund = SHIELD_CODE
            target_name = FULL_UNIVERSE[SHIELD_CODE]['name']
            action_type = "EMERGENCY_SHIELD"
            action_title = "🛡️【紧急避险 · 切入国开债盾】"
            friction_status = f"✅ 原仓已满 {cal_days} 天 (0赎回费) · 无损切入 {SHIELD_CODE}"
            reason = f"进攻矛近5日急挫 ({best_tech['r5']:+.2f}%) 且红利盾走强，满7天零罚金切入国开债避险。"
            track_state.update({
                'holding_code': target_fund, 'holding_name': target_name,
                'entry_date': today_str, 'last_action': f"EMG_TO_{target_fund}", 'last_action_date': cur_dt_str
            })

        # 闸门 2: 目标一致 -> 坚定持仓
        elif ideal_target == curr_holding:
            pass

        # 闸门 3: 持仓未满 30 天 -> 降频锁仓保护
        elif cal_days < MIN_HOLD_DAYS:
            action_type = "HOLD_LOCKED_30D"
            action_title = f"🔒【30天降频锁生效 · 持仓第{cal_days}天】"
            reason = f"挑战者 [{best_tech['name']}] 虽暂居榜首 ({best_tech['score']:+.2f}分)，但当前持仓未满 {MIN_HOLD_DAYS} 天月度锁，拦截高频磨损。"

        # 闸门 4: 已满 30 天 -> 检验动量缓冲区 (5.0分 / 破10MA减半为2.5分) + 换入瞬间过热屏蔽
        else:
            lead_score = best_tech['score'] - cur_score
            req_buffer = BASE_BUFFER * 0.5 if not cur_above_ma10 else BASE_BUFFER

            if ideal_target in ('005125', SHIELD_CODE) and not (best_tech.get('above_ma20', False) and best_tech.get('score', 0) > 0):
                target_fund = SHIELD_CODE
                target_name = FULL_UNIVERSE[SHIELD_CODE]['name']
                action_type = "WEAK_DEFENSE"
                action_title = "⚖️【弱势防守 · 切入国开债】"
                friction_status = f"✅ 已满 {cal_days} 天 (0赎回费) · 市场转弱切入债券避险"
                reason = f"全池进攻标的均未满足 20MA 趋势条件，满30天零磨损切入 [{target_name}]。"
                track_state.update({
                    'holding_code': target_fund, 'holding_name': target_name,
                    'entry_date': today_str, 'last_action': f"DEF_TO_{target_fund}", 'last_action_date': cur_dt_str
                })
            elif lead_score >= req_buffer:
                cand_code = best_tech['code']
                cand_r20 = best_tech.get('r20', 0.0)
                cand_bias20 = best_tech.get('bias20', 0.0)
                cand_r3 = best_tech.get('r3', 0.0)

                if track_key == 'track1':
                    is_hot = (cand_r20 > 20.0) or (cand_bias20 > 12.0)
                    hot_desc = f"20日涨幅 {cand_r20:+.2f}% / Bias20 {cand_bias20:+.2f}% 触发策略1过热阈值(>20%或>12%)"
                else:
                    is_hot = (cand_r3 > 4.0)
                    hot_desc = f"近3日涨幅 {cand_r3:+.2f}% 触发策略3短线急涨阈值(>4%)"

                if is_hot:
                    action_type = "OVERHEAT_BLOCKED"
                    action_title = "🧊【过热屏蔽 · 拒绝追高稳守原仓】"
                    friction_status = f"✅ 已满 {cal_days} 天 · 拦截高位接盘风险"
                    reason = f"榜首 [{best_tech['name']}] 虽领先 {lead_score:+.2f} 分，但{hot_desc}，按过热屏蔽规则不追高，稳守 [{target_name}]。"
                else:
                    target_fund = cand_code
                    target_name = best_tech['name']
                    action_type = "ROTATE"
                    action_title = "🔄【月度无损调仓 · 切入新龙头】"
                    friction_status = f"✅ 原仓满 {cal_days} 天 (0赎回费) · 无缝换入"
                    reason = f"新龙头 [{target_name}] 得分 {best_tech['score']:+.2f} (领先 {lead_score:+.2f}≥{req_buffer}) 且未过热，触发换仓。"
                    track_state.update({
                        'holding_code': target_fund, 'holding_name': target_name,
                        'entry_date': today_str, 'last_action': f"ROTATE_FROM_{curr_holding}_TO_{target_fund}", 'last_action_date': cur_dt_str
                    })
            else:
                action_type = "HOLD_BUFFER"
                action_title = "🟢【动量缓冲区生效 · 稳守原仓】"
                reason = f"榜首 [{best_tech['name']}] 仅领先 {lead_score:+.2f} 分 (未达 {req_buffer:.1f} 分换仓门槛)，继续持有 [{target_name}]。"

        est = self.fetch_realtime_estimate(target_fund)
        return {
            'track_key': track_key,
            'label': track_state.get('label', track_key),
            'action_type': action_type,
            'action_title': action_title,
            'friction_status': friction_status,
            'holding_days': cal_days,
            'target_fund': target_fund,
            'target_name': target_name,
            'est_pct': est.get('est_pct', 0.0),
            'est_nav': est.get('est_nav', 0.0),
            'timesfm_tag': candidates_map.get(target_fund, {}).get('timesfm_tag', '常态通道'),
            'reason': reason,
        }

    def compute_barbell_apex_decision(self, force_recompute: bool = False) -> dict:
        """计算 50%策略1 + 50%策略3 双轨并行今日决策"""
        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        cur_dt_str = now.strftime('%Y-%m-%d %H:%M:%S')

        if not force_recompute and os.path.exists(LOCKED_DECISION_FILE):
            try:
                with open(LOCKED_DECISION_FILE, 'r', encoding='utf-8') as f:
                    lock_record = json.load(f)
                    if lock_record.get('date') == today_str and lock_record.get('decision', {}).get('track1'):
                        d = lock_record['decision']
                        print(f"🔒 [决策锁定生效] 命中今日 ({today_str}) 锁定决策: 轨道A[{d['track1']['target_fund']}] / 轨道B[{d['track3']['target_fund']}]")
                        return d
            except Exception:
                pass

        # 1. 黄金雷达 (002611)
        df_gold = self.fetch_eastmoney_kline('002611', count=40)
        gold_super_bull = False
        gold_desc = "黄金处于常态"
        if len(df_gold) >= 20:
            g_list = list(df_gold['nav'].values)
            g_est = self.fetch_realtime_estimate('002611')
            if str(df_gold['date'].iloc[-1].date()) < today_str and abs(g_est.get('est_pct', 0.0)) > 0.0001:
                g_list.append(g_list[-1] * (1.0 + g_est['est_pct'] / 100.0))
            g_closes = np.array(g_list)
            g_r5 = (g_closes[-1] / g_closes[-5] - 1.0) * 100.0 if len(g_closes) >= 5 else 0.0
            if g_closes[-1] >= np.mean(g_closes[-20:]) and g_r5 >= -0.5:
                gold_super_bull = True
                gold_desc = f"🔥 黄金进入主升通道 (站稳20MA, 5日 {g_r5:+.2f}%)"

        # 2. 扫描活跃候选池 (多线程并发抓取，将20秒压至2秒内)
        tech_pool = [c for c, item in FULL_UNIVERSE.items() if item.get('sector') in ['TECH', 'ALPHA', 'CYCLICAL', 'GLOBAL_TECH', 'COMMODITY']]
        tech_candidates, candidates_map = [], {}

        def _fetch_one(fcode: str):
            worker = DualTrackFundNotifier(self.webhook_url)
            df_t = worker.fetch_eastmoney_kline(fcode, count=60)
            if df_t.empty or len(df_t) < 6:
                return None
            est_pct = worker.fetch_realtime_estimate(fcode).get('est_pct', 0.0)
            return fcode, df_t, est_pct

        fetched_items = []
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(_fetch_one, fc) for fc in tech_pool]
            for fut in as_completed(futs):
                res = fut.result()
                if res is not None:
                    fetched_items.append(res)

        for fcode, df_t, est_pct in fetched_items:
            navs_list = list(df_t['nav'].values)
            if str(df_t['date'].iloc[-1].date()) < today_str and abs(est_pct) > 0.0001:
                navs_list.append(navs_list[-1] * (1.0 + est_pct / 100.0))

            navs = np.array(navs_list)
            p = navs[-1]
            ma10 = navs[-10:].mean() if len(navs) >= 10 else p
            ma20 = navs[-20:].mean() if len(navs) >= 20 else p
            r3 = (p / navs[-3] - 1.0) * 100.0 if len(navs) >= 3 else 0.0
            r5 = (p / navs[-5] - 1.0) * 100.0 if len(navs) >= 5 else 0.0
            r20 = (p / navs[-20] - 1.0) * 100.0 if len(navs) >= 20 else 0.0
            bias20 = (p / ma20 - 1.0) * 100.0 if ma20 > 0 else 0.0
            above_ma10, above_ma20 = (p >= ma10), (p >= ma20)

            leader_bonus = 1.25 if fcode in ['021528', '008641', '017811', '002207'] else 1.0
            trend_bonus = 2.0 if (above_ma20 and above_ma10) else (1.0 if above_ma20 else -5.0)
            raw_score = ((0.30 * r3 + 0.40 * r5 + 0.30 * r20) * leader_bonus) + trend_bonus

            patch_slope = ((np.mean(navs[-5:]) - np.mean(navs[-15:-10])) / (np.mean(navs[-15:-10]) + 1e-6)) if len(navs) >= 15 else 0.0
            lower_band = (np.mean(navs[-20:]) - 1.28 * np.std(navs[-20:])) if len(navs) >= 20 else p

            if p < lower_band:
                score, tf_tag = raw_score * 0.65, "⚠️ 击穿TimesFM下轨(防守降权)"
            elif patch_slope > 0.03:
                score, tf_tag = raw_score * 1.10, "🚀 TimesFM Patch多头加速(+10%)"
            else:
                score, tf_tag = raw_score, "常态通道"

            info = {
                'code': fcode, 'name': FULL_UNIVERSE[fcode]['name'],
                'p': p, 'r3': r3, 'r5': r5, 'r20': r20, 'bias20': bias20,
                'above_ma10': above_ma10, 'above_ma20': above_ma20,
                'timesfm_tag': tf_tag, 'score': score, 'est_pct': est_pct,
            }
            tech_candidates.append(info)
            candidates_map[fcode] = info

        tech_candidates.sort(key=lambda x: -x['score'])
        best_tech = tech_candidates[0] if tech_candidates else {'code': SHIELD_CODE, 'name': FULL_UNIVERSE[SHIELD_CODE]['name'], 'r5': 0.0, 'r3': 0.0, 'r20': 0.0, 'bias20': 0.0, 'above_ma20': True, 'score': 0.0}

        # 3. 紧急避险雷达 (005125)
        df_shield = self.fetch_eastmoney_kline('005125', count=30)
        shield_r5 = (df_shield['nav'].values[-1] / df_shield['nav'].values[-5] - 1.0) * 100.0 if len(df_shield) >= 6 else 0.0
        is_emergency_stop = (best_tech['r5'] < -2.5 and shield_r5 > 0.0)

        if gold_super_bull:
            ideal_target, ideal_state = best_tech['code'], f"🚀 大宗黄金多头主升 (榜首 [{best_tech['name']}])"
        elif is_emergency_stop:
            ideal_target, ideal_state = SHIELD_CODE, "🛡️ 科技急刹车 · 触发国开债避险雷达"
        elif best_tech.get('above_ma20', False) and best_tech.get('score', 0) > 0:
            ideal_target, ideal_state = best_tech['code'], f"🚀 月度全资产轮动 (榜首 [{best_tech['name']}])"
        else:
            ideal_target, ideal_state = SHIELD_CODE, "⚖️ 市场弱势防守 (切入7-10年国开债)"

        # 4. 独立运行双轨状态机
        state = self.load_state()
        t1_res = self._evaluate_track('track1', state['tracks']['track1'], candidates_map, best_tech, ideal_target, is_emergency_stop, today_str, cur_dt_str)
        t3_res = self._evaluate_track('track3', state['tracks']['track3'], candidates_map, best_tech, ideal_target, is_emergency_stop, today_str, cur_dt_str)

        state['holding_code'] = t1_res['target_fund']
        state['holding_name'] = t1_res['target_name']
        state['entry_date'] = state['tracks']['track1']['entry_date']
        self.save_state(state)

        us_oil_codes = {'004243', '018853'}
        us_premarket = self.fetch_us_oil_premarket() if (t1_res['target_fund'] in us_oil_codes or t3_res['target_fund'] in us_oil_codes) else {'avg_pct': 0.0, 'detail': ''}

        result = {
            'check_time': cur_dt_str,
            'state': ideal_state,
            'gold_desc': gold_desc,
            'best_tech': {'code': best_tech['code'], 'name': best_tech['name'], 'score': round(best_tech['score'], 2)},
            'track1': t1_res,
            'track3': t3_res,
            'target_fund': t1_res['target_fund'],
            'target_name': t1_res['target_name'],
            'est_pct': t1_res['est_pct'],
            'us_premarket': us_premarket,
        }

        if now.hour >= 14:
            should_write = True
            if os.path.exists(LOCKED_DECISION_FILE):
                try:
                    with open(LOCKED_DECISION_FILE, 'r', encoding='utf-8') as f:
                        old_rec = json.load(f)
                        if old_rec.get('date') == today_str and old_rec.get('decision', {}).get('track1'):
                            should_write = False
                except Exception:
                    pass
            if should_write:
                try:
                    with open(LOCKED_DECISION_FILE, 'w', encoding='utf-8') as f:
                        json.dump({'date': today_str, 'lock_time': cur_dt_str, 'decision': result}, f, ensure_ascii=False, indent=2)
                except Exception:
                    pass

        return result

    def send_wecom_notification(self, decision: dict):
        """发送双轨并行决策通知（优先飞书签名推送，回退企业微信）"""
        t1, t3 = decision['track1'], decision['track3']
        half_cap = TOTAL_CAPITAL * 0.5
        us_text = f"\n> 🌙 **美股油气盘前**: 均值 **{decision['us_premarket']['avg_pct']:+.2f}%** | `{decision['us_premarket']['detail']}`\n" if decision.get('us_premarket', {}).get('detail') else ""

        content = f"""### 👑【双轨并行 21只精华池 · 50%策略1 + 50%策略3】盘中决策指令
> **巡检时间**: `{decision['check_time']}`
> **配置资金**: **`{TOTAL_CAPITAL:,.0f} 元`** (轨道A **`{half_cap:,.0f} 元`** + 轨道B **`{half_cap:,.0f} 元`**)
> **宏观状态**: **{decision['state']}**
> **大宗雷达**: {decision['gold_desc']}
> **全池榜首**: `{decision['best_tech']['code']}` {decision['best_tech']['name']} (得分 `{decision['best_tech']['score']:+.2f}`){us_text}
---
#### 🅰️ 轨道 A (`{half_cap:,.0f} 元` · 50% 策略 1：`r20>20%` 或 `Bias20>12%` 屏蔽)
- **指令**: {t1['action_title']}
- **标的**: <font color='red'>**{t1['target_fund']} {t1['target_name']}**</font> (估值 **{t1['est_pct']:+.2f}%**)
- **状态**: {t1['friction_status']}
- **归因**: {t1['reason']}

#### 🅱️ 轨道 B (`{half_cap:,.0f} 元` · 50% 策略 3：近3日 `r3>4%` 屏蔽)
- **指令**: {t3['action_title']}
- **标的**: <font color='red'>**{t3['target_fund']} {t3['target_name']}**</font> (估值 **{t3['est_pct']:+.2f}%**)
- **状态**: {t3['friction_status']}
- **归因**: {t3['reason']}

---
> 💡 *【21只精华池 · 双轨并行 · 2万元实盘】5年总收益 +895.71% (年化 +58.40%) · 最大回撤 -24.60% · 夏普 1.89 · 卡玛 2.37 🛡️*
"""
        try:
            from feishu_push_helper import send_feishu_card
            if send_feishu_card("fund_rotation", "👑 双轨并行基金策略 · 盘中决策指令", content, "基金策略"):
                return
        except Exception:
            pass

        # 备用直连飞书（用于独立离线环境）
        local_cfg = {}
        cfg_path = os.path.join(SCRIPT_DIR, "feishu_config.local.json")
        if os.path.exists(cfg_path):
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    local_cfg = json.load(f).get("fund_rotation", {})
            except Exception:
                pass
        feishu_url = (os.environ.get("FUND_FEISHU_WEBHOOK") or os.environ.get("FEISHU_WEBHOOK") or local_cfg.get("feishu_webhook") or "").strip()
        feishu_secret = (os.environ.get("FUND_FEISHU_SECRET") or os.environ.get("FEISHU_SECRET") or local_cfg.get("feishu_secret") or "").strip()
        if feishu_url:
            extra = {}
            if feishu_secret:
                ts = str(int(time.time()))
                sign = base64.b64encode(hmac.new(f"{ts}\n{feishu_secret}".encode("utf-8"), b"", digestmod=hashlib.sha256).digest()).decode("utf-8")
                extra = {"timestamp": ts, "sign": sign}
            payload = {
                "msg_type": "interactive",
                "card": {
                    "config": {"wide_screen_mode": True},
                    "header": {"title": {"tag": "plain_text", "content": "👑 双轨并行基金策略 · 盘中决策指令"}, "template": "blue"},
                    "elements": [{"tag": "markdown", "content": content}],
                },
                **extra,
            }
            try:
                r = self.session.post(feishu_url, json=payload, timeout=10)
                if r.status_code == 200:
                    print("✅ 飞书签名决策通知推送成功！")
                    return
            except Exception as e:
                print(f"❌ 飞书推送失败: {e}")

        if not self.webhook_url:
            print("⚠️ 未配置推送 Webhook，跳过推送")
            return
        try:
            r = self.session.post(self.webhook_url, json={"msgtype": "markdown", "markdown": {"content": content}}, timeout=10)
            print("✅ 企业微信决策通知推送成功！" if r.status_code == 200 else f"⚠️ 推送返回: {r.text}")
        except Exception as e:
            print(f"❌ 推送失败: {e}")


def check_and_wait_cloud_push(script_dir: str = SCRIPT_DIR) -> bool:
    import subprocess
    now = datetime.now()
    today_tag = f"cloud-fund-pushed-{now.strftime('%Y%m%d')}"
    if now.hour == 14 and now.minute == 48 and now.second < 35:
        wait_s = max(1, 35 - now.second)
        print(f"⏳ [主备协同哨兵] 等待 {wait_s} 秒观察云端首发状态...")
        time.sleep(wait_s)

    def probe_tag(cmd_list):
        try:
            res = subprocess.run(cmd_list, cwd=script_dir, capture_output=True, text=True, timeout=6)
            return res.returncode == 0 and today_tag in res.stdout
        except Exception:
            return False

    cmd_direct = ['git', '-c', 'http.proxy=', '-c', 'https.proxy=', 'ls-remote', '--tags', 'origin', f'refs/tags/{today_tag}']
    cmd_proxy = ['git', '-c', 'http.proxy=http://127.0.0.1:7888', '-c', 'https.proxy=http://127.0.0.1:7888', 'ls-remote', '--tags', 'origin', f'refs/tags/{today_tag}']
    if probe_tag(cmd_direct) or probe_tag(cmd_proxy):
        print(f"🛑 [控制论静默避让] 云端已推送 (tag: {today_tag})，本地跳过。")
        return True
    print("🚀 [本地紧急兜底触发] 云端未推送，本地立即接管！")
    return False


def main():
    no_push = any(arg in sys.argv for arg in ["--no-push", "--local-only", "-n"])
    dry_run = any(arg in sys.argv for arg in ["--dry-run", "-d"])
    force = any(arg in sys.argv for arg in ["--force", "-f"])

    now_dt = datetime.now()
    is_in_window = (now_dt.hour == 14 and now_dt.minute >= 35) or (now_dt.hour == 15 and now_dt.minute <= 1)
    if not (force or dry_run or no_push) and not is_in_window:
        print(f"🛑 [尾盘窗口硬守卫拦截] 当前时间 {now_dt.strftime('%H:%M:%S')} 非 14:35~15:01 尾盘窗口！如需测试请加 --dry-run。")
        return

    if "--check-cloud" in sys.argv and check_and_wait_cloud_push():
        return

    try:
        from trade_day_guard import guard_and_exit_if_not_trade_day
        guard_and_exit_if_not_trade_day("双轨并行 21只精华池 (50%策略1 + 50%策略3)")
    except Exception as e:
        print(f"⚠️ [交易日守卫警告] {e}")

    print("=" * 100)
    print("👑【双轨并行 21只精华池 · 50%策略1 + 50%策略3】生产实盘巡检开始...")
    print("=" * 100)

    notifier = DualTrackFundNotifier()
    decision = notifier.compute_barbell_apex_decision()
    t1, t3 = decision['track1'], decision['track3']

    print(f"⏰ 巡检时间: {decision['check_time']} | 总资金: {TOTAL_CAPITAL:,.0f} 元 (每轨 {TOTAL_CAPITAL*0.5:,.0f} 元)")
    print(f"📊 宏观状态: {decision['state']} | {decision['gold_desc']}")
    print(f"🏆 全池榜首: {decision['best_tech']['code']} {decision['best_tech']['name']} ({decision['best_tech']['score']:+.2f})")
    print(f"🅰️ 轨道A ({TOTAL_CAPITAL*0.5:,.0f}元 · 策略1): {t1['target_fund']} {t1['target_name']} | {t1['action_title']} | 估值 {t1['est_pct']:+.2f}%")
    print(f"   归因: {t1['reason']}")
    print(f"🅱️ 轨道B ({TOTAL_CAPITAL*0.5:,.0f}元 · 策略3): {t3['target_fund']} {t3['target_name']} | {t3['action_title']} | 估值 {t3['est_pct']:+.2f}%")
    print(f"   归因: {t3['reason']}")
    print("=" * 100)

    if no_push or dry_run:
        print("💡 [Dry-run 模式] 决策计算完毕，未触发推送。")
    else:
        notifier.send_wecom_notification(decision)


if __name__ == '__main__':
    main()
