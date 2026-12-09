# -*- coding: utf-8 -*-
"""
ETF 尾盘放量预警 (ETF Tail-Market Volume Burst Alert)

职责定位
--------
只做一件事：在尾盘关键时段（14:00-15:00）扫描宽基 ETF 的成交额放量、分时急拉托底、
买盘深度失衡等异动信号，把结果推送到飞书。

与 daily_dtb_monitor.py（纳指-双核银行 DTB-Apex 策略）完全独立：
  - daily_dtb_monitor.py  : 宏观底仓择时（513100/159509/601288/600036/518880）
  - 本文件                : ETF 尾盘放量异动雷达（510300/510500/512100/159915/588000/512880...）

数据链路
--------
IntradayScanner.scan_once() -> DataFetcher.get_realtime_quotes()（新浪/东财实时行情）
刻意不引入 ShareAuditor（T+1 官方份额审计），避免 akshare 依赖把推送链路拖死。

用法
----
    python national_team_tracker/etf_tail_volume_notifier.py
    python national_team_tracker/etf_tail_volume_notifier.py --dry-run
"""

import os
import sys
import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.dirname(_HERE)
for _p in (_PROJECT_ROOT, _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

from national_team_tracker.intraday_scanner import IntradayScanner

# 飞书推送策略键：决定环境变量前缀 ETF_TAIL_VOLUME_FEISHU_* 与本地配置键名
FEISHU_STRATEGY_KEY = 'etf_tail_volume'
FEISHU_TAG = 'ETF尾盘放量预警'

# ---------------------------------------------------------------------------
# 放量分级阈值（亿元）：与 IntradayScanner 的 40 分因子保持一致的口径
# ---------------------------------------------------------------------------
TIER_HEAVY_YI = 50.0    # 天量：单只宽基成交额破 50 亿
TIER_STRONG_YI = 20.0   # 显著放量：破 20 亿
TIER_ACTIVE_YI = 8.0    # 活跃：破 8 亿
ALERT_SCORE_LINE = 45   # 与 IntradayScanner 的 WARNING 档对齐


def _fmt_pct(v: float) -> str:
    return f"{v:+.2f}%"


def _fmt_yi(v: float) -> str:
    return f"{v:.1f}亿"


def classify_pool(metrics):
    """按成交额给全部监控标的做放量分级，返回 (heavy, strong, active)。"""
    heavy, strong, active = [], [], []
    for m in metrics:
        amt = m.get('amount_yi', 0.0) or 0.0
        if amt >= TIER_HEAVY_YI:
            heavy.append(m)
        elif amt >= TIER_STRONG_YI:
            strong.append(m)
        elif amt >= TIER_ACTIVE_YI:
            active.append(m)
    return heavy, strong, active


def aggregate_sectors(metrics):
    """按六大板块归集成交额与异动均分。"""
    flows = {}
    for m in metrics:
        cat = m.get('category', '其他')
        bucket = flows.setdefault(cat, {'amount': 0.0, 'score': 0.0, 'n': 0})
        bucket['amount'] += m.get('amount_yi', 0.0) or 0.0
        bucket['score'] += m.get('score', 0.0) or 0.0
        bucket['n'] += 1
    for cat, b in flows.items():
        b['avg_score'] = round(b['score'] / b['n'], 1) if b['n'] else 0.0
    return dict(sorted(flows.items(), key=lambda kv: kv[1]['amount'], reverse=True))


def build_verdict(data):
    """根据告警数量给出尾盘一句话结论。"""
    alerts = data.get('alerts', [])
    is_tail = data.get('is_tail_hour', False)
    critical = [a for a in alerts if a.level == 'CRITICAL']
    warning = [a for a in alerts if a.level == 'WARNING']

    if critical:
        return (f"🔴 **尾盘放量预警触发（{len(critical)} 只红色紧急）**"
                f"：出现天量级放量托底/急拉，国家队或大资金在尾盘集中动手，重点盯防。")
    if warning:
        scope = "尾盘关键时段" if is_tail else "盘中"
        return (f"🟡 **{scope}放量异动（{len(warning)} 只黄色预警）**"
                f"：成交额显著放大但尚未达红色阈值，需跟踪尾盘 15 分钟能否延续。")
    return "⚪ **今日无显著放量异动**：宽基成交额处于常态区间，未见尾盘突击护盘或爆量出货。"


def build_markdown(data, now_str):
    """拼装飞书 markdown 卡片正文。"""
    metrics = data.get('metrics', [])
    alerts = data.get('alerts', [])
    is_tail = data.get('is_tail_hour', False)
    heavy, strong, active = classify_pool(metrics)
    sectors = aggregate_sectors(metrics)

    lines = []
    lines.append(build_verdict(data))
    lines.append("")
    lines.append(f"**⏰ 扫描时点**：{now_str}（{'尾盘关键时段' if is_tail else '非尾盘时段'}）")
    lines.append(f"**📡 监控标的**：{data.get('total_etfs', len(metrics))} 只宽基 ETF · "
                 f"红色 {data.get('critical_count', 0)} / 黄色 {data.get('warning_count', 0)}")
    lines.append("")

    # ---- 一、触发告警的标的明细 ----
    lines.append("**🔥 放量告警明细**")
    if alerts:
        for a in alerts[:8]:
            icon = "🔴" if a.level == 'CRITICAL' else "🟡"
            reasons = "；".join(a.reasons) if a.reasons else "—"
            lines.append(
                f"{icon} `{a.code}` {a.name}｜异动分 **{a.score:.0f}**｜"
                f"{_fmt_pct(a.chg_pct)}｜成交 {_fmt_yi(a.amount_yi)}"
            )
            lines.append(f"　　└ {reasons}")
    else:
        lines.append("　　（无异动分 ≥ 45 的标的）")
    lines.append("")

    # ---- 二、成交额分级 ----
    lines.append("**📊 成交额放量分级**")
    def _tier_line(label, items):
        if not items:
            return f"　　{label}：无"
        body = "、".join(f"{m['name']} {_fmt_yi(m['amount_yi'])}" for m in items[:5])
        return f"　　{label}：{body}"

    lines.append(_tier_line(f"💥 天量 (≥{TIER_HEAVY_YI:.0f}亿)", heavy))
    lines.append(_tier_line(f"⚡ 显著放量 ({TIER_STRONG_YI:.0f}~{TIER_HEAVY_YI:.0f}亿)", strong))
    if active:
        lines.append(_tier_line(f"◦ 活跃 ({TIER_ACTIVE_YI:.0f}~{TIER_STRONG_YI:.0f}亿)", active))
    lines.append("")

    # ---- 三、板块资金分布 ----
    lines.append("**🧭 六大板块成交额分布**")
    for cat, b in sectors.items():
        lines.append(f"　　{cat}：{_fmt_yi(b['amount'])}（异动均分 {b['avg_score']}）")
    lines.append("")

    lines.append("> 口径说明：成交额与异动分来自新浪/东财实时行情；"
                 "异动分 = 量能 40 + 动量 30 + 尾盘加权 20 + 盘口失衡 10。"
                 "本卡片为盘面异动雷达，不构成买卖建议。")
    return "\n".join(lines)


def build_title(data, now_str):
    critical = data.get('critical_count', 0)
    warning = data.get('warning_count', 0)
    hhmm = now_str[11:16] if len(now_str) >= 16 else now_str
    if critical:
        return f"🔴 ETF尾盘放量预警 · {hhmm} · 红色紧急 {critical} 只"
    if warning:
        return f"🟡 ETF尾盘放量预警 · {hhmm} · 黄色预警 {warning} 只"
    return f"⚪ ETF尾盘放量扫描 · {hhmm} · 无显著异动"


def send_wecom(markdown_content: str, webhook_url: str):
    """企业微信备份通道（可选，未配置则静默跳过）。"""
    if not webhook_url:
        return
    try:
        import requests
    except Exception as e:
        print(f"[-] [企业微信] requests 不可用: {e}")
        return
    try:
        r = requests.post(
            webhook_url,
            json={"msgtype": "markdown", "markdown": {"content": markdown_content}},
            headers={"Content-Type": "application/json"},
            timeout=10,
        )
        print(f"[+] [企业微信] 推送响应: {r.text[:160]}")
    except Exception as e:
        print(f"[-] [企业微信] 推送异常: {e}")


def send_feishu(title: str, markdown_content: str) -> bool:
    """复用根目录统一飞书推送助手（HMAC-SHA256 签名卡片，三级回退取凭据）。"""
    try:
        from feishu_push_helper import send_feishu_card as _send
    except Exception as e:
        print(f"[-] [飞书] 无法导入 feishu_push_helper: {e}")
        return False
    try:
        return bool(_send(FEISHU_STRATEGY_KEY, title, markdown_content, FEISHU_TAG))
    except Exception as e:
        print(f"[-] [飞书] 推送异常: {e}")
        return False


def run(dry_run: bool = False, push_wecom: bool = True) -> dict:
    scanner = IntradayScanner()
    data = scanner.scan_once()

    beijing_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    now_str = beijing_now.strftime('%Y-%m-%d %H:%M:%S')

    title = build_title(data, now_str)
    markdown = build_markdown(data, now_str)

    print("=" * 78)
    print(f" 🇨🇳 {FEISHU_TAG} · {now_str}")
    print("=" * 78)
    print(markdown)
    print("=" * 78)

    if dry_run:
        print("🧪 [dry-run] 已跳过所有推送。")
        return {'title': title, 'markdown': markdown, 'data': data, 'pushed': False}

    ok = send_feishu(title, markdown)
    if push_wecom:
        send_wecom(markdown, os.environ.get('WECOM_WEBHOOK', ''))

    return {'title': title, 'markdown': markdown, 'data': data, 'pushed': ok}


def main():
    dry_run = '--dry-run' in sys.argv or '--dry_run' in sys.argv
    no_wecom = '--no-wecom' in sys.argv
    result = run(dry_run=dry_run, push_wecom=not no_wecom)

    # 飞书是主通道：未 dry-run 且推送失败时用非零码退出，让 CI 明确报红
    if not dry_run and not result['pushed']:
        print("🛑 [失败] 飞书推送未成功，请检查 ETF_TAIL_VOLUME_FEISHU_WEBHOOK / SECRET。")
        sys.exit(1)


if __name__ == '__main__':
    main()
