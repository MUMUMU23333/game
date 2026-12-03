# -*- coding: utf-8 -*-
"""把现有统计表迁移到 v2 结构（原始记录受 SHA-256 保护 + 动态视图分离）。
迁移只重排结构，明细数据行内容保持不变。"""
import os, sys, re, hashlib
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.abspath(__file__))
LEDGER = os.path.join(ROOT, "策略每日调仓与盈亏统计表.md")

DATA_BEGIN = "<!-- LEDGER-DATA-BEGIN -->"
DATA_END = "<!-- LEDGER-DATA-END -->"

STRATEGIES = {
    "godking":  "终极神王体 · 苍穹七十一矛（71矛）",
    "starbank": "科创-银行轮动 ETF（V5.9 Apex-Master，14矛）",
    "qixing":   "七星量化策略",
    "wufu":     "五福 5.2 策略",
    "fund":     "场外公募基金轮动（006503）",
}
ORDER = list(STRATEGIES)

def normalize(text):
    """规范化明细文本用于 hash：逐行去首尾空白、忽略空行、统一 LF。"""
    return "\n".join(l.strip() for l in text.splitlines() if l.strip())

def data_payload(sec):
    """与 update_ledger_v2.py 完全一致：指纹只覆盖纯数据内容（### 段起）。"""
    out, in_data = [], False
    for l in sec.splitlines():
        s = l.strip()
        if s.startswith("### "):
            in_data = True
        if in_data:
            out.append(s)
    return "\n".join(x for x in out if x)

def sha(text):
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()

md = open(LEDGER, encoding="utf-8").read()
if DATA_BEGIN in md:
    print("[INFO] 已是 v2 结构，无需迁移。")
    sys.exit(0)

# 从旧结构提取每个策略的明细数据行
by_name = {}
parts = re.split(r"\n###\s+", md)
for p in parts[1:]:
    head = p.splitlines()[0].strip() if p.splitlines() else ""
    rows = []
    for line in p.splitlines():
        if re.match(r"^\|\s*\d{4}-\d{2}-\d{2}\s*\|", line):
            rows.append(line.strip())
    if rows:
        by_name[head] = rows

data_lines = []
for key in ORDER:
    name = STRATEGIES[key]
    rows = by_name.get(name, [])
    data_lines.append(f"### {name}\n")
    data_lines.append("| 日期 | 持仓标的（权重）| 调仓动作 | 状态说明 | 当日收益(模拟) | 累计收益(区间) |")
    data_lines.append("| :--- | :--- | :--- | :--- | :---: | :---: |")
    data_lines.extend(rows)
    data_lines.append("")

DATA_SECTION = (
    DATA_BEGIN + "\n"
    + "## 一、[原始记录] 逐策略每日调仓与盈亏明细（append-only · 受完整性保护）\n\n"
    + "> 🔒 本区为**原始记录**：仅追加新日期，历史行永不改写；区块末尾的 SHA-256 指纹覆盖全部明细行，任何改动都会被脚本检测并拒绝运行。\n\n"
    + "\n".join(data_lines).rstrip() + "\n"
    + DATA_END
)
HASH = sha(data_payload(DATA_SECTION))

HEADER = (
    "# 📊 五大量化策略 · 每日调仓与盈亏统计表\n\n"
    "> **数据来源**：GitHub 仓库 `MUMUMU23333/game` 中各策略状态文件的每日提交快照（Git history），结合腾讯/新浪财经前复权日 K 收盘价推算。\n\n"
    "> **统计口径**：模拟跟随法——按当日快照的持仓权重收盘价满仓，次日收盘价卖出；未扣除滑点、佣金、印花税，涨停封板实际买不进的情况未剔除。**非官方实盘收益，仅供检查参考**。\n\n"
    "> 🔒 **数据有效性**：第一区「原始记录」受 SHA-256 完整性指纹保护，历史上任何一行被改动都会导致校验失败并停止更新。判断数据有效性请以原始记录区为准；第二区为自动重算的动态视图。\n"
)

FIELD_DESC = (
    "## 三、字段说明（固定）\n\n"
    "- **持仓标的（权重）**：该日收盘后策略快照的目标持仓及权重；`601288`=农业银行、`518880`=黄金ETF、`511880`=银华日利（现金管理）为防御/空仓替代。\n\n"
    "- **调仓动作**：与前一快照比较，新增标的记为「买入」、消失标的记为「卖出」；权重变化但标的相同记为「调仓」。\n\n"
    "- **当日收益(模拟)**：用前一交易日持仓权重 × 当日各标的前复权收盘涨跌幅加权得到。\n\n"
    "- **累计收益(区间)**：自该策略首个快照起的模拟复利累计。\n\n"
    "- **N/A（场外基金）**：006503 持仓为场外基金，无场内日 K，无法按收盘价逐日推算。\n"
)

CHANGELOG = (
    "## 四、更新日志（append-only，仅追加不改写）\n\n"
    "> 本表由 GitHub Actions 每交易日 15:30（北京时间）自动更新；仅追加新日期的原始记录行，历史行保持不变。\n\n"
    "- 迁移至 v2 结构：原始记录区加入 SHA-256 完整性指纹，动态视图与原始记录分离；明细数据行内容未改动。\n"
)

new_md = (
    HEADER + "\n---\n\n"
    + DATA_SECTION + "\n\n"
    + f"<!-- LEDGER-HASH: {HASH} -->\n\n"
    + "---\n\n"
    + "## 二、[动态视图] 10/30/60/90 交易日总览与快照覆盖（自动重算 · 非原始记录）\n\n"
    + "> ⚠️ 本区由脚本根据原始记录自动计算，每次运行可能变化；**判断数据有效性请以第一区原始记录为准**。多数策略快照只回溯至 8~11 月，60/90 日窗口样本不足，收益与 30 日相同是因为无更早数据，并非零波动。\n\n"
    + "> （总览表将在下次运行时自动填充）\n\n"
    + "---\n\n"
    + FIELD_DESC + "\n\n---\n\n"
    + CHANGELOG
)

open(LEDGER, "w", encoding="utf-8").write(new_md)
print(f"[OK] 迁移完成: {LEDGER}")
print(f"  明细数据行: {sum(len(v) for v in by_name.values())}")
print(f"  SHA-256: {HASH}")
