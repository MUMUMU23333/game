# -*- coding: utf-8 -*-
"""
策略每日调仓与盈亏统计表 · 增量自动更新脚本
=====================================================
设计原则（append-only）：
  1. 明细历史行一旦写入永不改写；每次运行只追加"新日期"的行。
  2. 总览表（10/30/60/90 交易日）按滚动窗口重算——这是唯一会变化的表格。
  3. 每次有新记录时，在"更新日志"追加一行（时间 + 新增行数）。
  4. 无任何新记录时不改动文件（避免无意义提交）。

数据来源：仓库内各策略状态文件的 git 提交历史 + 腾讯前复权日 K。
"""
import subprocess, json, urllib.request, os, sys, time, re
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.abspath(__file__))
LEDGER = os.path.join(ROOT, "策略每日调仓与盈亏统计表.md")
UA = {"User-Agent": "Mozilla/5.0"}
TZ_CN = "Asia/Shanghai"

STRATEGIES = {
    "godking":  {"path": ".godking_ultimate_state.json",                    "name": "终极神王体 · 苍穹七十一矛（71矛）", "kind": "weights"},
    "starbank": {"path": ".star_bank_state.json",                           "name": "科创-银行轮动 ETF（V5.9 Apex-Master，14矛）", "kind": "weights"},
    "qixing":   {"path": "quant_strategies/seven_stars/portfolio_state.json","name": "七星量化策略", "kind": "holding"},
    "wufu":     {"path": "quant_strategies/wufu_5_2/portfolio_state.json",   "name": "五福 5.2 策略", "kind": "holding"},
    "fund":     {"path": ".fund_rotation_state.json",                        "name": "场外公募基金轮动（006503）", "kind": "fund"},
}
ORDER = ["godking", "starbank", "qixing", "wufu", "fund"]

# ---------------- git 历史 ----------------
def git(*args):
    r = subprocess.run(["git", "-C", ROOT] + list(args), capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.stdout.strip()

def history_of(path):
    """返回 [(date, state)]，按日期升序；同日多提交取最后一个。"""
    raw = git("log", "--format=%H|%ad", "--date=short", "--", path)
    if not raw:
        return []
    bydate = {}
    for line in raw.splitlines():
        if "|" not in line:
            continue
        sha, d = line.split("|", 1)
        txt = git("show", f"{sha}:{path}")
        if not txt:
            continue
        try:
            bydate[d] = json.loads(txt)
        except Exception:
            continue
    return sorted(bydate.items())

# ---------------- 行情 ----------------
_kc = {}
def kline(mkt):
    """腾讯前复权日K，失败时回退新浪。带重试。返回 {date: close}。"""
    if mkt in _kc:
        return _kc[mkt]
    res = {}
    # 主源：腾讯
    url = f"http://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={mkt},day,,,400,qfq"
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
            node = d["data"][mkt]
            rows = node.get("qfqday") or node.get("day") or []
            res = {x[0]: float(x[2]) for x in rows if len(x) >= 3}
            if res:
                break
        except Exception as e:
            if attempt == 2:
                print(f"  [WARN] tencent kline {mkt}: {e!r}")
            time.sleep(1)
    # 备源：新浪
    if not res:
        sym = mkt
        sina = (f"https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                f"CN_MarketData.getKLineData?symbol={sym}&scale=240&ma=no&datalen=400")
        try:
            req = urllib.request.Request(sina, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as r:
                rows = json.loads(r.read().decode("utf-8", "replace"))
            res = {x["day"][:10]: float(x["close"]) for x in rows if isinstance(x, dict)}
        except Exception as e:
            print(f"  [WARN] sina kline {mkt}: {e!r}")
    _kc[mkt] = res
    time.sleep(0.05)
    return res

def to_market(code):
    c = str(code)
    if "." in c:
        b, ex = c.split(".")
        return ("sh" if ex.upper() in ("XSHG", "SH") else "sz") + b
    if c[:2] in ("51", "52", "56", "58", "60", "68", "50", "11"):
        return "sh" + c
    return "sz" + c

CAL = sorted(kline("sh510300"))
if not CAL:
    print("[FATAL] 无法获取交易日历（腾讯+新浪均失败），放弃本次更新以免破坏文件。")
    sys.exit(2)
TODAY = CAL[-1]

# ---------------- 构建序列 ----------------
def build_series(key):
    cfg = STRATEGIES[key]
    hist = history_of(cfg["path"])
    out = []
    for d, s in hist:
        if cfg["kind"] == "weights":
            w = dict(s.get("target_weights", {}))
            desc = str(s.get("stage_desc", ""))
        elif cfg["kind"] == "fund":
            c = s.get("holding_code")
            w = {c: 100.0} if c else {}
            desc = f"{s.get('holding_name','')} / {s.get('last_action','')}"
        else:
            c = s.get("current_holding")
            w = {c: 100.0} if c else {}
            desc = f"建仓价 {s.get('entry_price','')} 份额 {s.get('holding_shares','')}"
        out.append((d, w, desc))
    return out

def daily_returns(series):
    res = {}
    for i in range(1, len(series)):
        d0, w0, _ = series[i-1]
        d1 = series[i][0]
        r = 0.0
        for code, w in w0.items():
            k = kline(to_market(code))
            if d0 in k and d1 in k and k[d0] > 0:
                r += w/100.0 * (k[d1]/k[d0] - 1.0)
        res[d1] = r
    return res

def action_of(prev_w, cur_w):
    if prev_w is None:
        return "首次记录"
    old, new = set(prev_w), set(cur_w)
    if old == new:
        return "持有"
    parts = [f"卖出 {c}" for c in sorted(old-new)] + [f"买入 {c}" for c in sorted(new-old)]
    return "、".join(parts) if parts else "调仓"

def row_of(d, w, desc, action, daily, cum):
    wstr = "、".join(f"{c}({wt:.0f}%)" for c, wt in w.items()) or "空仓"
    dstr = f"{daily*100:+.2f}%" if daily is not None else "-"
    cstr = f"{cum*100:+.2f}%" if cum is not None else "-"
    desc = desc.replace("|", "/").replace("\n", " ")[:60]
    return f"| {d} | {wstr} | {action} | {desc} | {dstr} | {cstr} |"

# ---------------- 解析已有 MD ----------------
def parse_existing(md):
    """返回 {key: {date: row}}；按 ### 名称 定位段落。"""
    result = {}
    for key, cfg in STRATEGIES.items():
        result[key] = {}
    # 用 ### 名称 切段
    parts = re.split(r"\n###\s+", md)
    for p in parts[1:]:
        head = p.splitlines()[0].strip() if p.splitlines() else ""
        key = None
        for k, cfg in STRATEGIES.items():
            if head == cfg["name"]:
                key = k
                break
        if not key:
            continue
        for line in p.splitlines():
            m = re.match(r"^\|\s*(\d{4}-\d{2}-\d{2})\s*\|", line)
            if m:
                result[key][m.group(1)] = line.strip()
    return result

def parse_last_cum(row):
    if not row:
        return None
    cells = [c.strip() for c in row.strip().strip("|").split("|")]
    if len(cells) < 6:
        return None
    m = re.match(r"([+-]?[\d.]+)%", cells[5])
    return float(m.group(1))/100.0 if m else None

# ---------------- 总览表（完全基于 MD 已有行，自洽且不依赖网络） ----------------
def parse_row(detail_row):
    """从明细行解析 (date, holdings_set, actions, daily_ret, cum_ret)。"""
    cells = [c.strip() for c in detail_row.strip().strip("|").split("|")]
    if len(cells) < 6:
        return None
    d = cells[0]
    holdings = set(re.findall(r"\b([0-9]{6}(?:\.[A-Z]{4})?)\(", cells[1]))
    actions = cells[2]
    def pct(s):
        m = re.match(r"([+-]?[\d.]+)%", s)
        return float(m.group(1))/100.0 if m else None
    return {"date": d, "holdings": holdings, "actions": actions,
            "daily": pct(cells[4]), "cum": pct(cells[5])}

def overview_table(md_rows):
    """md_rows: {key: sorted list of (date, row)}。用累计收益列反推区间收益。"""
    lines = [
        "| 策略 | 窗口 | 快照数 | 买入笔数 | 卖出笔数 | 区间收益(模拟) | 数据覆盖 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for key in ORDER:
        rows = sorted(md_rows[key], key=lambda x: x[0])
        parsed = [(d, parse_row(r)) for d, r in rows]
        parsed = [(d, p) for d, p in parsed if p]
        n = len(parsed)
        first = parsed[0][0] if parsed else "-"
        dates = [d for d, _ in parsed]
        for w in (10, 30, 60, 90):
            start = CAL[-w-1] if len(CAL) > w else (CAL[0] if CAL else "0000-00-00")
            # 窗口起点前的最后一行作为基线
            c0 = 0.0
            for d, p in parsed:
                if d <= start and p["cum"] is not None:
                    c0 = p["cum"]
            sub = [(d, p) for d, p in parsed if start < d <= TODAY]
            # 买卖笔数：从"调仓动作"列的"买入/卖出"计数
            b = sl = 0
            for d, p in sub:
                b += len(re.findall(r"买入 ", p["actions"]))
                sl += len(re.findall(r"卖出 ", p["actions"]))
            # 区间收益 = 窗口末累计 - 基线累计（复利近似，用比值更准）
            c1 = sub[-1][1]["cum"] if sub and sub[-1][1]["cum"] is not None else c0
            if key == "fund" or c1 is None:
                ret = "N/A（场外基金）"
            else:
                ratio = (1+c1)/(1+c0)-1 if (1+c0) != 0 else 0.0
                ret = f"{ratio*100:+.2f}%"
            cover = "完整" if first <= start else f"仅 {n} 个快照（自 {first}）"
            lines.append(f"| {STRATEGIES[key]['name']} | {w}日 | {n} | {b} | {sl} | {ret} | {cover} |")
    return "\n".join(lines)

# ---------------- 主流程 ----------------
def main():
    if not os.path.exists(LEDGER):
        print(f"[ERR] 找不到 {LEDGER}")
        sys.exit(1)
    with open(LEDGER, encoding="utf-8") as f:
        md = f.read()

    existing = parse_existing(md)
    all_series, all_daily = {}, {}
    for key in ORDER:
        all_series[key] = build_series(key)
        all_daily[key] = daily_returns(all_series[key])

    print(f"交易日历最新: {TODAY}")
    new_rows_total = 0

    # 构造新的段落二
    sec2_parts = []
    for key in ORDER:
        cfg = STRATEGIES[key]
        s = all_series[key]
        dl = all_daily[key]
        ex = existing[key]

        # 逐日生成：已有日期沿用原文，新日期现场计算
        rows = []
        prev_w = None
        cum = 0.0
        # 先放入全部已有历史行（即使 git 历史被重写也不删）
        merged = dict(ex)  # date -> row
        last_date = max(ex) if ex else ""
        base_cum = parse_last_cum(ex[last_date]) if ex else 0.0
        base_cum = base_cum if base_cum is not None else 0.0
        prior_w = None
        # 只追加严格晚于已有最后日期的新快照（历史改写/同日重复一律不动）。
        # 日历尚未覆盖的新日期也照样追加（当日收益先记 "-"，次日 K 线更新后可回填机制见下）。
        for d, w, desc in sorted(s, key=lambda x: x[0]):
            if d <= last_date:
                continue
            daily = dl.get(d)
            if daily is not None:
                base_cum = (1+base_cum)*(1+daily)-1
                newcum = None if key == "fund" else base_cum
            else:
                # 当日 K 线尚未生成（提前运行时）：先跳过该日期，等次日运行时日历补齐再追加。
                # 这样避免出现收益永久为 "-" 的空行。
                continue
            merged[d] = row_of(d, w, desc, action_of(prior_w, w), daily, newcum)
            new_rows_total += 1
            prior_w = w
        rows = [merged[d] for d in sorted(merged)]
        added = len([d for d in merged if d not in ex])

        block = (
            f"### {cfg['name']}\n\n"
            f"> 快照数：{len(rows)} · 区间：{rows[0].split('|')[1].strip() if rows else '-'} ~ {rows[-1].split('|')[1].strip() if rows else '-'}\n\n"
            "| 日期 | 持仓标的（权重）| 调仓动作 | 状态说明 | 当日收益(模拟) | 累计收益(区间) |\n"
            "| :--- | :--- | :--- | :--- | :---: | :---: |\n"
            + "\n".join(rows)
        )
        sec2_parts.append(block)
        print(f"  {key}: {len(s)} 快照, 已有 {len(ex)}, 新增 {added}")

    if new_rows_total == 0:
        print("[INFO] 无新记录，文件保持不变。")
        return

    # 拆分原文档
    chunks = md.split("\n---\n")
    header = chunks[0] if chunks else ""
    sec4 = chunks[4] if len(chunks) > 4 else ""

    # 更新头部日期
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    header = re.sub(r"> \*\*统计截止\*\*：\d{4}-\d{2}-\d{2}（北京时间） · \*\*生成日期\*\*：[^\n]+",
                    f"> **统计截止**：{TODAY}（北京时间） · **生成日期**：{now}", header)

    # 更新日志
    log_line = f"- {now} · 自动更新：新增 {new_rows_total} 条每日记录（明细历史行未改写）"
    if "## 四、更新日志" not in sec4:
        sec4 = ("\n## 四、更新日志\n\n"
                "> 本表由 GitHub Actions 每日自动更新；仅追加新日期的明细行，历史行保持不变。\n\n"
                + log_line + "\n")
    else:
        sec4 = sec4.rstrip() + "\n" + log_line + "\n"

    # 用合并后的最终行生成总览（自洽，不受网络波动影响）
    final_rows = {key: [] for key in ORDER}
    for key, block in zip(ORDER, sec2_parts):
        for line in block.splitlines():
            m = re.match(r"^\|\s*(\d{4}-\d{2}-\d{2})\s*\|", line)
            if m:
                final_rows[key].append((m.group(1), line.strip()))

    new_md = (
        header.rstrip() + "\n\n---\n\n"
        + "## 一、10 / 30 / 60 / 90 交易日总览对比\n\n"
        + overview_table(final_rows) + "\n\n"
        + "> ⚠️ **注意**：多数策略 Git 快照只回溯至 11 月（71矛 19 个 / 基金 7 个），60/90 日窗口实际有效样本不足，收益与 30 日相同是因为无更早数据，并非期间零波动。\n\n"
        + "---\n\n"
        + "## 二、逐策略每日调仓与盈亏明细\n\n"
        + "\n\n".join(sec2_parts) + "\n\n"
        + "---\n\n"
        + chunks[3].strip() + "\n"
        + "\n---\n" + sec4
    )

    with open(LEDGER, "w", encoding="utf-8") as f:
        f.write(new_md)
    print(f"[OK] 写入完成：新增 {new_rows_total} 行")

if __name__ == "__main__":
    main()
