# -*- coding: utf-8 -*-
"""
统一飞书自定义机器人签名推送模块 (HMAC-SHA256)。
线上优先读取环境变量 (GitHub Secrets)，线下读取 feishu_config.local.json（已加入 .gitignore）。
"""
import base64
import hashlib
import hmac
import json
import os
import time
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_CFG_PATH = os.path.join(BASE_DIR, "feishu_config.local.json")


def resolve_feishu_creds(strategy_key: str):
    prefix = strategy_key.upper()
    local_cfg = {}
    if os.path.exists(LOCAL_CFG_PATH):
        try:
            with open(LOCAL_CFG_PATH, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            local_cfg = data.get(strategy_key, {}) if isinstance(data, dict) else {}
        except Exception:
            local_cfg = {}

    webhook = (
        os.environ.get(f"{prefix}_FEISHU_WEBHOOK")
        or os.environ.get("FEISHU_WEBHOOK")
        or local_cfg.get("feishu_webhook")
        or ""
    ).strip()
    secret = (
        os.environ.get(f"{prefix}_FEISHU_SECRET")
        or os.environ.get("FEISHU_SECRET")
        or local_cfg.get("feishu_secret")
        or ""
    ).strip()
    return webhook, secret


def send_feishu_card(strategy_key: str, title: str, content: str, title_tag: str = "") -> bool:
    webhook_url, secret = resolve_feishu_creds(strategy_key)
    if not webhook_url:
        return False

    tag = title_tag or strategy_key
    extra = {}
    if secret:
        ts = str(int(time.time()))
        string_to_sign = f"{ts}\n{secret}"
        sign = base64.b64encode(
            hmac.new(string_to_sign.encode("utf-8"), b"", digestmod=hashlib.sha256).digest()
        ).decode("utf-8")
        extra["timestamp"] = ts
        extra["sign"] = sign

    md = content
    if len(md.encode("utf-8")) > 18000:
        md = md[:8000] + "\n\n> *(内容过长已自动截断)*"

    payload = {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": "blue",
            },
            "elements": [{"tag": "markdown", "content": md}],
        },
        **extra,
    }
    headers = {"Content-Type": "application/json"}
    for _ in range(3):
        try:
            resp = requests.post(webhook_url, json=payload, headers=headers, timeout=10)
            body = resp.json() if "application/json" in resp.headers.get("content-type", "") else {}
            if resp.status_code == 200 and body.get("code") in (0, None) and body.get("StatusCode", 0) == 0:
                print(f"✅ [{tag}] 飞书签名推送成功！")
                return True
            print(f"⚠️ [{tag}] 飞书返回异常: {resp.status_code} {resp.text[:160]}")
        except Exception as e:
            print(f"⚠️ [{tag}] 飞书推送异常: {e}")
        time.sleep(1.2)
    return False
