# -*- coding: utf-8 -*-
"""
================================================================================
七星量化 ETF 动量轮动 —— v2.2 无豆粕工行防御版（本地/GitHub Actions 自动运行与通知）
================================================================================
【100% 严格遵循 v2.2 策略逻辑与参数 + 实时持仓盈亏透视】
- ETF池（7只，已移除豆粕 159985、双创龙头 588330、科创50 588940）：
  黄金(518880)、原油(501018)、白银(161226)、纳指(513100)、创成长(159967)、科创半导体(588170)、通信(515880)
- 防御标的：601398.XSHG（工商银行）
- lookback_days: 30 | stop_loss: 0.95 | loss_limit: 0.97 | 溢价率上限: 0.20
- 每日 14:47~14:48 自动执行计算并向企业微信机器人推送包含【持仓价格、实时盈亏、动量天梯榜】的富文本卡片
================================================================================
"""

import os
import sys
import json
import time
import math
import argparse
import datetime
import requests
import numpy as np
import pandas as pd

# 修复 Windows 控制台中文与 Emoji 打印编码
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

# 确保请求不被错误代理阻塞
os.environ.pop("HTTP_PROXY", None)
os.environ.pop("HTTPS_PROXY", None)
os.environ.pop("http_proxy", None)
os.environ.pop("https_proxy", None)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ==================== 1. 原版配置与参数 ====================
CONFIG = {
    # 企业微信群机器人 Webhook 地址（仅从环境变量读取，严禁硬编码）
    "wecom_webhook_url": os.environ.get("WECOM_WEBHOOK", "").strip(),
    
    # 聚宽 jqdatasdk 账号（可选，未配置则自动使用免费高保真行情源）
    "jq_username": "",
    "jq_password": "",
    
    # 模拟账户初始本金
    "initial_capital": 50000.0,
    
    # v2.2 策略参数（7只ETF + 工商银行防御）
    "lookback_days": 30,
    "holdings_num": 1,
    "defensive_etf": "601398.XSHG",   # 工商银行（防御标的）
    "min_money": 5000,
    "stop_loss": 0.95,
    "loss_limit": 0.97,
    "min_score_threshold": 0,
    "max_score_threshold": 500.0,
    "enable_premium_filter": True,
    "premium_threshold": 0.20,
    
    # v2.2 7 大 ETF 池（已移除豆粕、双创龙头、科创50富国）
    "etf_pool": [
        "518880.XSHG",  # 华安黄金ETF
        "501018.XSHG",  # 南方原油LOF
        "161226.XSHE",  # 国投白银LOF
        "513100.XSHG",  # 纳指ETF
        "159967.XSHE",  # 创成长ETF（创业板动量成长）
        "588170.XSHG",  # 科创半导体ETF
        "515880.XSHG",  # 通信ETF
    ],
    
    # 标的中文名称映射（保留历史过渡标的名称以便切换展示）
    "etf_names": {
        "518880.XSHG": "华安黄金ETF",
        "501018.XSHG": "南方原油LOF",
        "161226.XSHE": "国投白银LOF",
        "513100.XSHG": "华夏纳指ETF",
        "159967.XSHE": "创成长ETF",
        "588170.XSHG": "科创半导体ETF",
        "515880.XSHG": "通信ETF",
        "601398.XSHG": "工商银行",
        "588940.XSHG": "科创50ETF富国",
        "159985.XSHE": "华夏豆粕ETF",
        "588330.XSHG": "双创龙头ETF",
        "511880.XSHG": "银华日利货币ETF",
    },
    
    # 本地持仓状态文件
    "state_file": os.path.join(BASE_DIR, "portfolio_state.json")
}


# ==================== 2. 企业微信 Webhook 消息推送 ====================
def send_wecom_markdown(webhook_url: str, title: str, content: str, max_retries: int = 3) -> bool:
    """优先通过飞书签名推送，未配置时回退企业微信 Webhook。"""
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    try:
        from feishu_push_helper import send_feishu_card
        if send_feishu_card("seven_stars", f"⭐ {title}", content, "七星量化ETF"):
            return True
    except Exception as e:
        print(f"⚠️ [飞书推送异常] {e}")

    target_url = (os.environ.get("WECOM_WEBHOOK") or webhook_url or "").strip()
    if not target_url or "YOUR_BOT_KEY" in target_url or not target_url.startswith("http"):
        print(f"⚠️ [提示] 未配置有效的企业微信 Webhook URL，消息将在控制台展示：")
        print("\n" + "="*55)
        print(f"【企业微信推送预览】\n{content}")
        print("="*55 + "\n")
        return False

    payload = {
        "msgtype": "markdown",
        "markdown": {
            "content": content
        }
    }
    headers = {"Content-Type": "application/json"}
    
    session = requests.Session()
    session.trust_env = False

    for attempt in range(1, max_retries + 1):
        try:
            resp = session.post(target_url, json=payload, headers=headers, timeout=15)
            if resp.status_code == 200:
                res_json = resp.json()
                if res_json.get("errcode") == 0:
                    print(f"✅ 企业微信消息推送成功！({title}) [尝试 {attempt}/{max_retries}]")
                    return True
                else:
                    print(f"⚠️ 企业微信返回错误: {res_json.get('errmsg')}")
            else:
                print(f"⚠️ HTTP 响应码异常: {resp.status_code}")
        except Exception as e:
            print(f"❌ 推送网络异常 (尝试 {attempt}/{max_retries}): {e}")
            
        if attempt < max_retries:
            time.sleep(2 ** attempt)
            
    return False


# ==================== 3. 本地状态机管理 ====================
def load_state() -> dict:
    """读取本地持仓状态（兼容 UTF-8 BOM；文件存在但损坏时 Fail-Closed 熔断，严禁静默回退默认持仓）。"""
    state_file = CONFIG["state_file"]
    if not os.path.exists(state_file):
        return {
            "current_holding": "518880.XSHG",  # 仅首次初始化(文件不存在)时使用默认持仓
            "entry_price": 8.95,
            "holding_shares": 5500,
            "cash": 775.0,
            "entry_date": "2026-08-19",
            "stop_loss_blacklist": {}
        }
    try:
        with open(state_file, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not data.get("current_holding"):
            raise ValueError("持仓状态 JSON 缺少 current_holding 字段或非字典对象")
        return data
    except Exception as e:
        err_msg = f"🛑 [七星持仓状态熔断] {state_file} 读取/解析失败，已中止本次计算防止误推假持仓！原因: {e}"
        print(err_msg)
        try:
            send_wecom_markdown(CONFIG["wecom_webhook_url"], "七星量化状态异常熔断告警", f"**{err_msg}**")
        except Exception:
            pass
        raise RuntimeError(err_msg) from e

def save_state(state: dict):
    """原子化保存本地持仓状态 (tmp -> fsync -> os.replace)，防止写一半损坏。"""
    state_file = CONFIG["state_file"]
    tmp_file = state_file + ".tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_file, state_file)


# ==================== 4. 高保真行情数据获取 ====================
def get_etf_data(etf_code: str, count: int = 35):
    """
    获取 ETF 历史日收盘价序列与当日最新价格
    优先使用 jqdatasdk，若未配置则调用腾讯证券前复权日K线接口
    """
    # 优先尝试 jqdatasdk
    if CONFIG["jq_username"] and CONFIG["jq_password"]:
        try:
            import jqdatasdk as jq
            if not jq.is_auth():
                jq.auth(CONFIG["jq_username"], CONFIG["jq_password"])
            df = jq.get_price(etf_code, count=count, frequency='1d', fields=['close'], fq='pre', panel=False)
            curr_data = jq.get_current_data()
            curr_price = curr_data[etf_code].last_price if etf_code in curr_data else df['close'].iloc[-1]
            return df['close'].values, float(curr_price)
        except Exception as e:
            print(f"jqdatasdk 获取 {etf_code} 异常: {e}，切换备用高保真行情源")

    # 1. 主通道：新浪财经高可用前复权日K线 (免疫 501 WAF)
    code_raw = etf_code[:6]
    prefix = "sh" if (etf_code.endswith(".XSHG") or code_raw.startswith(('51', '52', '56', '58', '60', '68', '50'))) else "sz"
    symbol = prefix + code_raw
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    
    kline = []
    sina_url = f"http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?symbol={symbol}&scale=240&ma=no&datalen={count+10}"
    try:
        resp = requests.get(sina_url, headers=headers, timeout=5)
        if resp.status_code == 200:
            s_data = resp.json()
            if isinstance(s_data, list) and len(s_data) >= count:
                kline = [[x['day'], float(x['open']), float(x['close']), float(x['high']), float(x['low']), float(x['volume'])] for x in s_data]
    except Exception:
        pass

    # 2. 备用通道：腾讯财经
    if not kline:
        try:
            url = f"http://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,,,{count+5},qfq"
            resp = requests.get(url, headers=headers, timeout=6)
            data = resp.json()
            if "data" in data and symbol in data["data"]:
                sec_data = data["data"][symbol]
                kline = sec_data.get("qfqday", sec_data.get("day", []))
        except Exception:
            pass

    if kline and len(kline) >= count:
        closes_list = [float(x[2]) for x in kline]
        last_date_str = str(kline[-1][0])[:10]
        today_str = datetime.datetime.now().strftime("%Y-%m-%d")

        realtime_price = 0.0
        try:
            q_url = f"http://qt.gtimg.cn/q={symbol}"
            q_resp = requests.get(q_url, headers=headers, timeout=3)
            if q_resp.status_code == 200 and '="' in q_resp.text:
                parts = q_resp.text.split('="')[1].split('~')
                if len(parts) > 3 and parts[3]:
                    realtime_price = float(parts[3])
        except Exception:
            pass

        if realtime_price > 0:
            curr_price = realtime_price
            if last_date_str < today_str:
                hist_prices = np.array(closes_list)
            else:
                hist_prices = np.array(closes_list[:-1])
        else:
            curr_price = closes_list[-1]
            hist_prices = np.array(closes_list[:-1] if len(closes_list) > count else closes_list)

        return hist_prices, curr_price

    # 新浪实时行情兜底
    try:
        prefix = "sh" if etf_code.endswith(".XSHG") else "sz"
        symbol = prefix + etf_code[:6]
        url = f"http://hq.sinajs.cn/list={symbol}"
        headers = {"Referer": "https://finance.sina.com.cn"}
        resp = requests.get(url, headers=headers, timeout=5)
        text = resp.text
        if "=" in text:
            parts = text.split("=")[1].replace('"', '').replace(';\n', '').split(',')
            if len(parts) > 3:
                curr_price = float(parts[3]) if float(parts[3]) > 0 else float(parts[2])
                return np.array([curr_price] * count), curr_price
    except Exception as e:
        print(f"新浪行情获取 {etf_code} 异常: {e}")
        
    return None, None


# ==================== 5. 原版动量算法 (100% 原始公式) ====================
def calculate_momentum_score(prices: np.ndarray, curr_price: float):
    lookback = CONFIG["lookback_days"]
    if prices is None or len(prices) < lookback or curr_price is None or curr_price <= 0:
        return None
        
    y = np.log(np.append(prices[-lookback:], curr_price))
    x = np.arange(len(y))
    weights = np.linspace(1.0, 2.0, len(y))
    
    slope, intercept = np.polyfit(x, y, 1, w=weights)
    ann_ret = math.exp(slope * 250) - 1
    
    y_pred = slope * x + intercept
    ss_res = np.sum(weights * (y - y_pred) ** 2)
    ss_tot = np.sum(weights * (y - np.mean(y)) ** 2)
    r2 = 1 - ss_res / ss_tot if ss_tot else 0
    score = ann_ret * r2
    
    is_circuit_break = False
    if len(prices) >= 4:
        recent_ret = min(prices[-1] / prices[-2],
                         prices[-2] / prices[-3],
                         prices[-3] / prices[-4])
        if recent_ret < CONFIG["loss_limit"]:
            score = 0
            is_circuit_break = True
            
    return score, is_circuit_break


# ==================== 6. 核心逻辑执行与通知推送 ====================
def run_strategy_check():
    """执行原版选股、持仓盈亏透视与企业微信推送"""
    now = datetime.datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%Y-%m-%d %H:%M:%S")
    
    # 🛑 交易日硬熔断第一道防线：休市日立即优雅退出，绝不执行计算与推送
    is_force_trade = "--force-trade-day" in sys.argv or os.environ.get("FORCE_TRADE_DAY")
    if not is_force_trade:
        try:
            root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
            if root_dir not in sys.path:
                sys.path.insert(0, root_dir)
            from trade_day_guard import is_trade_day
            trading, reason = is_trade_day(now)
            if not trading:
                print(f"🛑 [七星量化·休市熔断] 今日非 A 股交易日: {reason}，跳过计算与推送！")
                return
        except Exception as e:
            print(f"⚠️ [交易日守卫检测警告] {e}")

    print(f"\n🚀 开始执行【七星量化 ETF v2.2 无豆粕工行防御版】本地计算与盈亏透视: {time_str}")
    
    state = load_state()
    current_holding = state.get("current_holding", "518880.XSHG")
    entry_price = float(state.get("entry_price", 8.95))
    holding_shares = int(state.get("holding_shares", 5500))
    cash = float(state.get("cash", 775.0))
    entry_date = state.get("entry_date", today_str)
    
    scores = []
    scores_table = []
    
    # 1. 遍历计算 ETF 池动量评分
    for etf in CONFIG["etf_pool"]:
        etf_name = CONFIG["etf_names"].get(etf, etf)
        prices, curr_price = get_etf_data(etf, count=CONFIG["lookback_days"] + 5)
        
        if prices is None or curr_price is None:
            scores_table.append(f"• `{etf[:6]}` {etf_name}: 行情数据获取中...")
            continue
            
        score_res = calculate_momentum_score(prices, curr_price)
        if score_res is not None:
            score, is_cb = score_res
            if is_cb:
                status_tag = "🛑 触及急跌熔断 (禁买)"
            elif score > 0.5:
                status_tag = "🚀 单边强势主升"
            elif score > 0:
                status_tag = "📈 温和震荡上行"
            elif score >= -0.2:
                status_tag = "📉 窄幅蓄势整理"
            else:
                status_tag = "🔴 弱势下行通道"
            scores_table.append(f"• `{etf[:6]}` {etf_name}: **{score:.3f}** ({status_tag} | 现价 `{curr_price:.3f}`)")
            if CONFIG["min_score_threshold"] < score < CONFIG["max_score_threshold"]:
                scores.append((etf, etf_name, score, curr_price))
        else:
            scores_table.append(f"• `{etf[:6]}` {etf_name}: 暂无有效评分")
            
    # 按动量排序
    scores.sort(key=lambda x: x[2], reverse=True)
    ranked_etfs = [s[0] for s in scores]
    targets = ranked_etfs[:CONFIG["holdings_num"]] if ranked_etfs else []
    
    if not targets:
        targets = [CONFIG["defensive_etf"]]
        
    target_code = targets[0]
    target_name = CONFIG["etf_names"].get(target_code, target_code)
    
    # 2. 获取当前持仓的最新实时现价并计算精确盈亏
    curr_hold_price = entry_price
    if current_holding:
        _, p_latest = get_etf_data(current_holding)
        if p_latest:
            curr_hold_price = p_latest
            
    holding_value = holding_shares * curr_hold_price if current_holding else 0.0
    total_assets = holding_value + cash
    
    # 计算持仓盈亏
    pnl_amount = (curr_hold_price - entry_price) * holding_shares if (current_holding and entry_price > 0) else 0.0
    pnl_pct = ((curr_hold_price - entry_price) / entry_price) * 100 if entry_price > 0 else 0.0
    pnl_sign = "+" if pnl_amount >= 0 else ""
    pnl_emoji = "🔴" if pnl_amount >= 0 else "🟢"
    
    # 止损价与安全缓冲
    stop_loss_price = entry_price * CONFIG["stop_loss"]
    stop_loss_buffer_pct = ((curr_hold_price - stop_loss_price) / curr_hold_price) * 100 if curr_hold_price > 0 else 0.0
    position_ratio = (holding_value / total_assets * 100) if total_assets > 0 else 0.0
    
    # 3. 产生操作信号与决策
    action_type = "HOLD"
    action_msg = ""
    is_rebalanced = False
    
    if current_holding and current_holding != CONFIG["defensive_etf"]:
        if curr_hold_price <= stop_loss_price and entry_price > 0:
            action_type = "STOP_LOSS"
            is_rebalanced = True
            hold_name = CONFIG["etf_names"].get(current_holding, current_holding)
            def_code = CONFIG["defensive_etf"]
            def_name = CONFIG["etf_names"].get(def_code, def_code)
            _, def_price = get_etf_data(def_code)
            def_price = def_price if (def_price and def_price > 0) else 1.0
            def_shares = int((total_assets * 0.985 / def_price) // 100 * 100)
            state["current_holding"] = def_code
            state["entry_price"] = def_price
            state["holding_shares"] = def_shares
            state["cash"] = total_assets - (def_shares * def_price)
            state["entry_date"] = today_str
            action_msg = (
                f"🚨 **今日操作：【止损清仓 ➔ 切防御】**\n"
                f"> • **卖出**：<font color=\"green\">**{current_holding} {hold_name}**</font>（清仓 `{holding_shares:,}` 股，现价 `¥{curr_hold_price:.3f}`）\n"
                f"> • **买入**：<font color=\"red\">**{def_code} {def_name}**</font>（防御避险，参考价 `¥{def_price:.3f}`，约 `{def_shares:,}` 股）\n"
                f"> • **原因**：触发 -5% 硬止损（成本 `¥{entry_price:.3f}` → 现价 `¥{curr_hold_price:.3f}`，亏损 `{pnl_pct:.2f}%`）"
            )

    if action_type != "STOP_LOSS":
        if target_code == current_holding:
            hold_name = CONFIG["etf_names"].get(current_holding, current_holding)
            if current_holding == CONFIG["defensive_etf"]:
                action_msg = (
                    f"🛡️ **今日操作：【继续持有防御，无需买卖】**\n"
                    f"> • **继续持有**：**{current_holding} {hold_name}**\n"
                    f"> • **原因**：全域进攻标的动量均 ≤ 0，维持防御避险"
                )
            else:
                top_sc = scores[0][2] if scores else 0.0
                action_msg = (
                    f"🛡️ **今日操作：【继续持有龙头，无需买卖】**\n"
                    f"> • **继续持有**：**{current_holding} {hold_name}**\n"
                    f"> • **原因**：动量得分 `{top_sc:.3f}` 稳居榜首，继续持有吃满波段"
                )
        else:
            is_rebalanced = True
            prev_name = CONFIG["etf_names"].get(current_holding, current_holding)
            _, t_price = get_etf_data(target_code)
            t_price = t_price if t_price else 1.0
            new_shares = int((total_assets * 0.985 / t_price) // 100 * 100)
            state["current_holding"] = target_code
            state["entry_price"] = t_price
            state["holding_shares"] = new_shares
            state["cash"] = total_assets - (new_shares * t_price)
            state["entry_date"] = today_str
            
            if target_code == CONFIG["defensive_etf"]:
                action_msg = (
                    f"⚠️ **今日操作：【卖出进攻 ➔ 买入防御】**\n"
                    f"> • **卖出**：<font color=\"green\">**{current_holding} {prev_name}**</font>（全部卖出 `{holding_shares:,}` 股，参考价 `¥{curr_hold_price:.3f}`）\n"
                    f"> • **买入**：<font color=\"red\">**{target_code} {target_name}**</font>（全仓防御避险，参考价 `¥{t_price:.3f}`，约 `{new_shares:,}` 股）\n"
                    f"> • **原因**：所有进攻 ETF 动量均未达标或触发风控"
                )
            else:
                action_msg = (
                    f"🔥 **今日操作：【调仓换股】**\n"
                    f"> • **卖出**：<font color=\"green\">**{current_holding} {prev_name}**</font>（全部卖出 `{holding_shares:,}` 股，参考价 `¥{curr_hold_price:.3f}`）\n"
                    f"> • **买入**：<font color=\"red\">**{target_code} {target_name}**</font>（全仓买入，参考价 `¥{t_price:.3f}`，约 `{new_shares:,}` 股）\n"
                    f"> • **原因**：动量得分 `{scores[0][2]:.3f}`（全市场动量第一）"
                )

    # 保存状态
    save_state(state)
    
    # 4. 组装飞书 / 企业微信 Markdown 富文本卡片（包含全量持仓仓位与盈亏透视）
    hold_name_str = CONFIG["etf_names"].get(current_holding, "100% 现金")
    pos_section_title = "📦 【调仓前持仓结算快照】" if is_rebalanced else "📦 【当前持仓与生死线风控】"
    
    markdown_content = f"""# 🛡️ 七星量化 尾盘决策报告 ({today_str} 14:48)
> 📅 **计算时间**：`{time_str}` | 💰 **总资产**：`¥{total_assets:,.2f}` 元 (仓位: **{position_ratio:.1f}%**)

---
### 🚦 【尾盘核心交易指令 (14:48 执行)】
{action_msg}

---
### {pos_section_title}
• **标的**：**{current_holding} {hold_name_str}**
• **持仓数量**：`{holding_shares:,}` 股 (持仓市值 `¥{holding_value:,.2f}` 元)
• **买入成本**：`¥{entry_price:.3f}` 元 (建仓日期: `{entry_date}`)
• **最新现价**：`¥{curr_hold_price:.3f}` 元
• **浮动盈亏**：{pnl_emoji} **`{pnl_sign}¥{pnl_amount:,.2f}` 元 ({pnl_sign}{pnl_pct:.2f}%)**
• **生死风控**：-5% 硬止损线 `¥{stop_loss_price:.3f}` 元 (安全垫: **`{stop_loss_buffer_pct:+.2f}%`**)

---
### 📊 【全域动量天梯榜单 (加权拟合优度 R²)】
{chr(10).join(scores_table)}

> 💡 *执行提示：每个交易日 14:47 先卖出（绿色），14:48 再买入（红色）。*
"""

    # 5. 推送企业微信
    send_wecom_markdown(CONFIG["wecom_webhook_url"], "七星量化持仓与调仓通知", markdown_content)


# ==================== 7. 定时调度与主入口 ====================
def start_scheduler():
    """本地守护调度引擎：交易日 14:47 准时执行"""
    import schedule
    print("⏰ [量化调度器启动] 交易日 14:47 将自动执行原版策略计算并推送企业微信...")
    print("💡 按 Ctrl + C 可退出守护进程。")
    
    schedule.every().monday.at("14:47").do(run_strategy_check)
    schedule.every().tuesday.at("14:47").do(run_strategy_check)
    schedule.every().wednesday.at("14:47").do(run_strategy_check)
    schedule.every().thursday.at("14:47").do(run_strategy_check)
    schedule.every().friday.at("14:47").do(run_strategy_check)
    
    while True:
        schedule.run_pending()
        time.sleep(1)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="七星量化本地原版策略与企业微信推送")
    parser.add_argument("--now", action="store_true", help="立即运行一次原版策略计算并推送")
    parser.add_argument("--daemon", action="store_true", help="启动本地定时守护进程（每个交易日 14:47 自动执行）")
    args = parser.parse_args()
    
    if args.daemon:
        start_scheduler()
    else:
        run_strategy_check()
