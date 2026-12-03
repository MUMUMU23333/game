# -*- coding: utf-8 -*-
"""
策略每日调仓与盈亏统计表 v2 · 完整性保护的追加式自动更新
================================================================
数据有效性设计（核心）：
  1. 原始记录区（LEDGER-DATA-BEGIN/END 之间）受 SHA-256 指纹保护。
     运行前先校验：若历史明细行被改动（哪怕一个字符），立即停止并报警，不写入。
  2. 原始记录区只追加"晚于已有最后日期"的新行；历史行绝不改写/删除。
  3. 追加成功后重算指纹，并把新指纹写入 LEDGER-HASH 注释。
  4. 动态视图区（总览）由脚本重算，明确标注非原始记录。
  5. 更新日志 append-only。
"""
import subprocess, json, urllib.request, os, sys, time, re
from datetime import datetime
REFRESH_VIEW = "--refresh-view" in sys.argv

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.abspath(__file__))
LEDGER = os.path.join(ROOT, "策略每日调仓与盈亏统计表.md")
UA = {"User-Agent": "Mozilla/5.0"}

DATA_BEGIN = "<!-- LEDGER-DATA-BEGIN -->"
DATA_END = "<!-- LEDGER-DATA-END -->"
HASH_RE = re.compile(r"<!-- LEDGER-HASH:\s*([0-9a-f]{64})\s*-->")

STRATEGIES = {
    "godking":  {"path": ".godking_ultimate_state.json",                     "name": "终极神王体 · 苍穹七十一矛（71矛）", "kind": "weights"},
    "starbank": {"path": ".star_bank_state.json",                            "name": "科创-银行轮动 ETF（V5.9 Apex-Master，14矛）", "kind": "weights"},
    "qixing":   {"path": "quant_strategies/seven_stars/portfolio_state.json", "name": "七星量化策略", "kind": "holding"},
    "wufu":     {"path": "quant_strategies/wufu_5_2/portfolio_state.json",    "name": "五福 5.2 策略", "kind": "holding"},
    "fund":     {"path": ".fund_rotation_state.json",                         "name": "场外公募基金轮动（006503）", "kind": "fund"},
}
ORDER = list(STRATEGIES)

def git(*args):
    r = subprocess.run(["git", "-C", ROOT] + list(args), capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.stdout.strip()

def history_of(path):
    raw = git("log", "--format=%H|%ad", "--date=short", "--", path)
    if not raw:
        return []
    bydate = {}
    for line in raw.splitlines():
        if "|" not in line: continue
        sha, d = line.split("|", 1)
        txt = git("show", f"{sha}:{path}")
        if txt:
            try: bydate[d] = json.loads(txt)
            except Exception: pass
    return sorted(bydate.items())

# ---------------- 行情 ----------------
_kc = {}
def kline(mkt):
    if mkt in _kc: return _kc[mkt]
    res = {}
    for attempt in range(3):
        try:
            url = f"http://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={mkt},day,,,400,qfq"
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
            node = d["data"][mkt]
            rows = node.get("qfqday") or node.get("day") or []
            res = {x[0]: float(x[2]) for x in rows if len(x) >= 3}
            if res: break
        except Exception:
            time.sleep(1)
    if not res:
        try:
            sina = (f"https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                    f"CN_MarketData.getKLineData?symbol={mkt}&scale=240&ma=no&datalen=400")
            req = urllib.request.Request(sina, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as r:
                rows = json.loads(r.read().decode("utf-8", "replace"))
            if isinstance(rows, list):
                res = {x["day"][:10]: float(x["close"]) for x in rows if isinstance(x, dict)}
        except Exception as e:
            print(f"  [WARN] kline {mkt}: {e!r}")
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
    print("[FATAL] 交易日历获取失败（腾讯+新浪均不可用），放弃更新以免破坏数据。")
    sys.exit(2)
TODAY = CAL[-1]

# ---------------- 结构解析 / 校验 ----------------
def normalize(text):
    return "\n".join(l.strip() for l in text.splitlines() if l.strip())

def sha(text):
    import hashlib
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()

def extract_data_section(md):
    if DATA_BEGIN not in md or DATA_END not in md:
        return None
    start = md.index(DATA_BEGIN)
    end = md.index(DATA_END) + len(DATA_END)
    return md[start:end]

def data_payload(sec):
    """指纹只覆盖"纯数据内容"：从每个 ### 策略段的表头开始，到区尾；
    忽略说明性文字（说明文字变化不应影响数据有效性判定）。"""
    lines = sec.splitlines()
    out = []
    in_data = False
    for l in lines:
        s = l.strip()
        if s.startswith("### "):
            in_data = True
        if in_data:
            out.append(s)
    return "\n".join(x for x in out if x)

def parse_existing(data_sec):
    result = {k: {} for k in ORDER}
    cur = None
    for line in data_sec.splitlines():
        h = re.match(r"^###\s+(.+)$", line.strip())
        if h:
            cur = None
            for k, cfg in STRATEGIES.items():
                if h.group(1).strip() == cfg["name"]:
                    cur = k; break
            continue
        m = re.match(r"^\|\s*(\d{4}-\d{2}-\d{2})\s*\|", line)
        if m and cur:
            result[cur][m.group(1)] = line.strip()
    return result

def parse_cum(row):
    cells = [c.strip() for c in row.strip().strip("|").split("|")]
    if len(cells) < 6: return None
    m = re.match(r"([+-]?[\d.]+)%", cells[5])
    return float(m.group(1))/100.0 if m else None

def build_series(key):
    cfg = STRATEGIES[key]
    out = []
    for d, s in history_of(cfg["path"]):
        if cfg["kind"] == "weights":
            w = dict(s.get("target_weights", {})); desc = str(s.get("stage_desc", ""))
        elif cfg["kind"] == "fund":
            c = s.get("holding_code"); w = {c: 100.0} if c else {}
            desc = f"{s.get('holding_name','')} / {s.get('last_action','')}"
        else:
            c = s.get("current_holding"); w = {c: 100.0} if c else {}
            desc = f"建仓价 {s.get('entry_price','')} 份额 {s.get('holding_shares','')}"
        out.append((d, w, desc))
    return out

def daily_returns(series):
    res = {}
    for i in range(1, len(series)):
        d0, w0, _ = series[i-1]; d1 = series[i][0]
        r = 0.0
        for code, w in w0.items():
            k = kline(to_market(code))
            if d0 in k and d1 in k and k[d0] > 0:
                r += w/100.0*(k[d1]/k[d0]-1.0)
        res[d1] = r
    return res

def action_of(prev_w, cur_w):
    if prev_w is None: return "首次记录"
    old, new = set(prev_w), set(cur_w)
    if old == new: return "持有"
    parts = [f"卖出 {c}" for c in sorted(old-new)] + [f"买入 {c}" for c in sorted(new-old)]
    return "、".join(parts) if parts else "调仓"

def row_of(d, w, desc, action, daily, cum):
    wstr = "、".join(f"{c}({wt:.0f}%)" for c, wt in w.items()) or "空仓"
    dstr = f"{daily*100:+.2f}%" if daily is not None else "-"
    cstr = f"{cum*100:+.2f}%" if cum is not None else "-"
    desc = desc.replace("|", "/").replace("\n", " ")[:60]
    return f"| {d} | {wstr} | {action} | {desc} | {dstr} | {cstr} |"

# ---------------- 动态视图 ----------------
def parse_row(row):
    cells = [c.strip() for c in row.strip().strip("|").split("|")]
    if len(cells) < 6: return None
    def pct(s):
        m = re.match(r"([+-]?[\d.]+)%", s)
        return float(m.group(1))/100.0 if m else None
    return {"actions": cells[2], "cum": pct(cells[5])}

def overview_table(existing):
    lines = ["| 策略 | 窗口 | 快照数 | 买入笔数 | 卖出笔数 | 区间收益(模拟) | 数据覆盖 |",
             "| :--- | :---: | :---: | :---: | :---: | :---: | :--- |"]
    for key in ORDER:
        rows = sorted(existing[key].items())
        parsed = [(d, parse_row(r)) for d, r in rows]
        parsed = [(d, p) for d, p in parsed if p]
        n = len(parsed); first = parsed[0][0] if parsed else "-"
        for w in (10, 30, 60, 90):
            start = CAL[-w-1] if len(CAL) > w else CAL[0]
            c0 = 0.0
            for d, p in parsed:
                if d <= start and p["cum"] is not None: c0 = p["cum"]
            sub = [(d, p) for d, p in parsed if start < d <= TODAY]
            b = sum(len(re.findall(r"买入 ", p["actions"])) for _, p in sub)
            sl = sum(len(re.findall(r"卖出 ", p["actions"])) for _, p in sub)
            c1 = sub[-1][1]["cum"] if sub and sub[-1][1]["cum"] is not None else c0
            if key == "fund" or c1 is None: ret = "N/A（场外基金）"
            else:
                ratio = (1+c1)/(1+c0)-1 if (1+c0) != 0 else 0.0
                ret = f"{ratio*100:+.2f}%"
            cover = "完整" if first <= start else f"仅 {n} 个快照（自 {first}）"
            lines.append(f"| {STRATEGIES[key]['name']} | {w}日 | {n} | {b} | {sl} | {ret} | {cover} |")
    return "\n".join(lines)

# ---------------- 主流程 ----------------
def main():
    if not os.path.exists(LEDGER):
        print(f"[ERR] 找不到 {LEDGER}"); sys.exit(1)
    md = open(LEDGER, encoding="utf-8").read()
    data_sec = extract_data_section(md)
    if data_sec is None:
        print("[FATAL] 找不到原始记录区标记，拒绝更新。"); sys.exit(3)

    # === 完整性校验（数据有效性第一道闸门）===
    m = HASH_RE.search(md)
    if not m:
        print("[FATAL] 找不到完整性指纹，拒绝更新。"); sys.exit(3)
    expect = m.group(1)
    actual = sha(data_payload(data_sec))
    if actual != expect:
        print("=" * 70)
        print("🚨 [完整性校验失败] 原始记录区已被改动，与指纹不符！")
        print(f"   期望指纹: {expect}")
        print(f"   实际指纹: {actual}")
        print("   为保护数据有效性，本次更新已中止，未写入任何内容。")
        print("=" * 70)
        sys.exit(4)
    print(f"[OK] 完整性校验通过: {actual[:16]}...")

    existing = parse_existing(data_sec)
    new_total = 0
    data_blocks = []
    for key in ORDER:
        cfg = STRATEGIES[key]
        series = build_series(key)
        dl = daily_returns(series)
        ex = existing[key]
        merged = dict(ex)
        last_date = max(ex) if ex else ""
        base = parse_cum(ex[last_date]) if ex else 0.0
        base = base if base is not None else 0.0
        prior_w = None
        for d, w, desc in sorted(series, key=lambda x: x[0]):
            if d <= last_date: continue
            daily = dl.get(d)
            if daily is None: continue
            base = (1+base)*(1+daily)-1
            merged[d] = row_of(d, w, desc, action_of(prior_w, w), daily, None if key=="fund" else base)
            new_total += 1
            prior_w = w
        existing[key] = merged  # 供动态视图使用最新
        block = [f"### {cfg['name']}", "",
                 "| 日期 | 持仓标的（权重）| 调仓动作 | 状态说明 | 当日收益(模拟) | 累计收益(区间) |",
                 "| :--- | :--- | :--- | :--- | :---: | :---: |"]
        block += [merged[d] for d in sorted(merged)]
        data_blocks.append("\n".join(block))
        print(f"  {key}: 已有 {len(ex)}, 新增 {len(merged)-len(ex)}")

    if new_total == 0 and not REFRESH_VIEW:
        print("[INFO] 无新记录，文件保持不变（数据有效性未受影响）。")
        return
    if new_total == 0 and REFRESH_VIEW:
        print("[INFO] 无新记录，但 --refresh-view 模式将重算动态视图（原始记录区不动）。")

    # 构造新的原始记录区
    new_data_sec = (DATA_BEGIN + "\n"
        + "## 一、[原始记录] 逐策略每日调仓与盈亏明细（append-only · 受完整性保护）\n\n"
        + "> 🔒 本区为**原始记录**：仅追加新日期，历史行永不改写；区块指纹覆盖全部明细行，任何改动都会被脚本检测并拒绝运行。\n\n"
        + "\n\n".join(data_blocks) + "\n" + DATA_END)
    new_hash = sha(data_payload(new_data_sec))

    # 动态视图区
    ov = ("## 二、[动态视图] 10/30/60/90 交易日总览（自动重算 · 非原始记录）\n\n"
          + "> ⚠️ 本区由脚本根据原始记录自动计算，每次运行可能变化；**判断数据有效性请以第一区原始记录为准**。\n\n"
          + overview_table(existing))

    # 更新日志
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    log_line = f"- {now} · 自动追加 {new_total} 条每日记录（历史行未改写；指纹 {new_hash[:12]}…）"
    changelog = "## 四、更新日志（append-only）\n\n> 本表由 GitHub Actions 每交易日 15:30（北京时间）自动更新；仅追加新日期的原始记录行。\n\n"
    # 提取旧更新日志的追加行
    old_logs = [l for l in md.splitlines() if re.match(r"^- \d{4}-\d{2}-\d{2} \d{2}:\d{2} ·", l)]
    changelog += log_line + "\n" + "\n".join(old_logs) + "\n"

    # 固定头部/字段说明（从旧文件提取以保持完全一致）
    head = md.split(DATA_BEGIN)[0]
    tail = md.split("## 三、字段说明", 1)
    field_desc = "## 三、字段说明" + tail[1].split("## 四、更新日志")[0].split("---\n\n")[0] if len(tail) > 1 else ""

    new_md = (head + DATA_BEGIN + "\n"
        + new_data_sec.split("\n", 1)[1]
        + f"\n\n<!-- LEDGER-HASH: {new_hash} -->\n\n---\n\n"
        + ov + "\n\n---\n\n"
        + field_desc.strip() + "\n\n---\n\n"
        + changelog)

    open(LEDGER, "w", encoding="utf-8").write(new_md)
    print(f"[OK] 写入完成：新增 {new_total} 行；新指纹 {new_hash}")

if __name__ == "__main__":
    main()
