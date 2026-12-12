#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从飞书多维表格读取日报数据，写出 data.json（供 HTML 自动加载）。

环境变量:
  FEISHU_APP_ID        飞书应用 App ID
  FEISHU_APP_SECRET    飞书应用 App Secret
  BITABLE_APP_TOKEN    多维表格 app_token（默认 NFjdbAG04anifmsBtWYcaIm9nmg）
  TABLE_LOGISTICS      物流揽收 table_id（可选，默认见下）
  TABLE_FEE            费用情况 table_id（可选，默认见下）
  OUTPUT_PATH          输出路径，默认 data.json

仅标准库；GitHub Actions 无需额外安装依赖。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

TZ = timezone(timedelta(hours=8))
FEISHU_BASE = "https://open.feishu.cn/open-apis"

# 墨西哥俏贝丽自营仓日报 Base
DEFAULT_APP_TOKEN = "NFjdbAG04anifmsBtWYcaIm9nmg"
DEFAULT_TABLE_LOGISTICS = "tblw8kShfWMa56kZ"   # 物流揽收
DEFAULT_TABLE_FEE = "tbloACwhDLRzXlmq"         # 费用情况


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def http_json(method: str, url: str, payload=None, token: str | None = None):
    data = None
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code} {url}: {detail}") from e
    if body.get("code") not in (0, None):
        raise RuntimeError(f"Feishu error code={body.get('code')} msg={body.get('msg')} url={url}")
    return body


def get_tenant_token(app_id: str, app_secret: str) -> str:
    body = http_json(
        "POST",
        f"{FEISHU_BASE}/auth/v3/tenant_access_token/internal",
        {"app_id": app_id, "app_secret": app_secret},
    )
    token = body.get("tenant_access_token")
    if not token:
        raise RuntimeError(f"No tenant_access_token: {body}")
    return token


def list_records(token: str, app_token: str, table_id: str) -> list[dict]:
    """分页拉取全部记录。"""
    items: list[dict] = []
    page_token = ""
    while True:
        url = (
            f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables/{table_id}/records"
            f"?page_size=100"
        )
        if page_token:
            url += f"&page_token={page_token}"
        body = http_json("GET", url, token=token)
        data = body.get("data") or {}
        items.extend(data.get("items") or [])
        if not data.get("has_more"):
            break
        page_token = data.get("page_token") or ""
        if not page_token:
            break
    return items


def field_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, list):
        # rich text: [{"text": "...", "type": "text"}]
        parts = []
        for x in v:
            if isinstance(x, dict):
                parts.append(x.get("text") or x.get("name") or "")
            else:
                parts.append(str(x))
        return "".join(parts).strip()
    if isinstance(v, dict):
        return (v.get("text") or "").strip()
    return str(v).strip()


def field_num(v) -> float:
    if v is None or v == "":
        return 0
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, list) and v:
        return field_num(v[0])
    if isinstance(v, dict):
        return field_num(v.get("value"))
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return 0


def parse_date_short(v) -> str:
    """返回 MM.DD，用于物流行日期。"""
    if v is None or v == "":
        return ""
    if isinstance(v, (int, float)):
        # ms timestamp
        ms = int(v)
        if ms > 10**12:
            ms = ms // 1000
        dt = datetime.fromtimestamp(ms, tz=TZ)
        return f"{dt.month:02d}.{dt.day:02d}"
    if isinstance(v, str):
        s = v.strip()
        # 2026-12-12
        if len(s) >= 10 and s[4] == "-" and s[7] == "-":
            try:
                dt = datetime.strptime(s[:10], "%Y-%m-%d")
                return f"{dt.month:02d}.{dt.day:02d}"
            except ValueError:
                pass
        # 12.12 / 12/12
        s2 = s.replace("/", ".")
        if "." in s2:
            return s2
        return s
    return str(v)


def parse_date_iso(v) -> str:
    """返回 YYYY-MM-DD。"""
    if v is None or v == "":
        return ""
    if isinstance(v, (int, float)):
        ms = int(v)
        if ms > 10**12:
            ms = ms // 1000
        return datetime.fromtimestamp(ms, tz=TZ).strftime("%Y-%m-%d")
    if isinstance(v, str):
        s = v.strip()
        if len(s) >= 10 and s[4] == "-":
            return s[:10]
        # MM.DD → 当年
        if "." in s:
            try:
                mm, dd = s.split(".")[:2]
                year = datetime.now(tz=TZ).year
                return f"{year}-{int(mm):02d}-{int(dd):02d}"
            except ValueError:
                return s
        return s
    return str(v)


def short_from_iso(iso: str) -> str:
    if not iso or len(iso) < 10:
        return iso
    p = iso.split("-")
    return f"{p[1]}.{p[2]}"


WINDOW_DAYS = 7


def short_to_date(short: str, year: int) -> datetime | None:
    try:
        m, d = short.split(".")
        return datetime(year, int(m), int(d), tzinfo=TZ)
    except Exception:
        return None


def last_n_days(items: list, date_getter, n: int = WINDOW_DAYS) -> list:
    """只保留最近 n 天（含端点）。date_getter 返回 datetime 或 None。"""
    if not items:
        return []
    parsed = []
    for it in items:
        dt = date_getter(it)
        if dt is not None:
            parsed.append((dt, it))
    if not parsed:
        return list(items)
    max_dt = max(p[0] for p in parsed)
    cutoff = datetime(max_dt.year, max_dt.month, max_dt.day, tzinfo=TZ) - timedelta(days=n - 1)
    out = [it for dt, it in parsed if dt >= cutoff]
    out.sort(key=lambda it: date_getter(it) or cutoff)
    return out


def _dedupe(items):
    seen = set()
    out = []
    for d in items:
        key = (d.get("date"), d.get("amount"))
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


def build_db(logistics, fee_records, app_token: str) -> dict:
    # --- logistics days ---
    days = []
    for rec in logistics:
        f = rec.get("fields") or {}
        total = int(field_num(f.get("运单总数")))
        tracked = int(field_num(f.get("有轨迹")))
        untracked = int(field_num(f.get("未轨迹")))
        unknown = int(field_num(f.get("未知-美客多")))
        draft = int(field_num(f.get("草稿待提交")))
        canceled = int(field_num(f.get("已取消")))
        # 校验：若总数与分项和不一致，以分项和为准（防手滑）
        s = tracked + untracked + unknown + draft + canceled
        if total <= 0:
            total = s
        date_s = parse_date_short(f.get("日期"))
        if not date_s:
            continue
        days.append(
            {
                "date": date_s,
                "total": total,
                "tracked": tracked,
                "untracked": untracked,
                "unknown": unknown,
                "draft": draft,
                "canceled": canceled,
            }
        )

    def day_key(d):
        try:
            m, dd = d["date"].split(".")
            return (int(m), int(dd))
        except Exception:
            return (0, 0)

    days.sort(key=day_key)

    # 7 天窗口：只保留最近 7 天物流
    days = last_n_days(
        days,
        lambda d: short_to_date(d.get("date") or "", datetime.now(tz=TZ).year),
        n=WINDOW_DAYS,
    )

    # --- fees：类型=出库扣费 / 仓租费用 ---
    deductions = []  # 出库扣费
    rent_fees = []   # 仓租费用
    currency = "MXN"
    for rec in fee_records:
        f = rec.get("fields") or {}
        typ = field_text(f.get("类型"))
        amount = field_num(f.get("金额"))
        iso = parse_date_iso(f.get("日期"))
        cur = field_text(f.get("货币"))
        if cur:
            currency = cur
        short = short_from_iso(iso) if iso else parse_date_short(f.get("日期"))
        if not short or amount == 0:
            continue
        note = field_text(f.get("备注"))
        if "仓租" in typ:
            rent_fees.append({"date": short, "amount": amount, **({"note": note} if note else {})})
        else:
            # 出库扣费（默认/空类型按出库处理）
            deductions.append({"date": short, "amount": amount})

    deductions.sort(key=lambda x: (x.get("date") or ""))
    rent_fees.sort(key=lambda x: (x.get("date") or ""))

    # 7 天窗口锚点：物流最新日 或 任一费用最新日
    cand = [d for d in [days[-1]["date"] if days else "",
                        deductions[-1]["date"] if deductions else "",
                        rent_fees[-1]["date"] if rent_fees else ""] if d]
    anchor_short = max(cand) if cand else ""
    if anchor_short:
        year_a = datetime.now(tz=TZ).year
        anchor_dt = short_to_date(anchor_short, year_a)
        if anchor_dt:
            cut = datetime(anchor_dt.year, anchor_dt.month, anchor_dt.day, tzinfo=TZ) - timedelta(
                days=WINDOW_DAYS - 1
            )

            def _in7(item):
                dt = short_to_date(item.get("date") or "", year_a)
                return dt is not None and dt >= cut

            deductions = [x for x in deductions if _in7(x)]
            rent_fees = [x for x in rent_fees if _in7(x)]

    deductions = _dedupe(deductions)
    rent_fees = _dedupe(rent_fees)

    # --- history: 当日运单量 = 物流表该日「运单总数」，不做跨日累加 ---
    history = []
    for d in days:
        short = d["date"]
        # spent: 截至该日的费用累计（出库 + 仓租）
        spent = sum(x["amount"] for x in deductions if x["date"] and x["date"] <= short)
        spent += sum(x["amount"] for x in rent_fees if x["date"] and x["date"] <= short)
        try:
            mm, dd = short.split(".")
            iso_d = f"{datetime.now(tz=TZ).year}-{int(mm):02d}-{int(dd):02d}"
        except Exception:
            iso_d = short
        history.append(
            {
                "date": iso_d,
                # 与多维表【运单总数】一致：仅当天，不累计
                "total": d["total"],
                "tracked": d["tracked"],
                "untracked": d["untracked"],
                "unknown": d["unknown"],
                "draft": d["draft"],
                "canceled": d["canceled"],
                "spent": int(spent) if abs(spent - int(spent)) < 1e-6 else spent,
            }
        )
    history.reverse()
    # 历史日报只保留最近 7 天
    history = history[:WINDOW_DAYS]

    report_date = history[0]["date"] if history else datetime.now(tz=TZ).strftime("%Y-%m-%d")

    return {
        "title": "墨西哥俏贝丽自营仓",
        "current": {
            "reportDate": report_date,
            "days": days,
            "fees": {
                "currency": currency,
                "deductions": deductions,
                "rentFees": rent_fees,
            },
        },
        "history": history,
        "_meta": {
            "source": "feishu_bitable_auto",
            "app_token": app_token,
            "synced_at": datetime.now(tz=TZ).strftime("%Y-%m-%d %H:%M:%S%z"),
            "days_count": len(days),
            "deduction_count": len(deductions),
            "rent_fee_count": len(rent_fees),
        },
    }


def main() -> int:
    app_id = env("FEISHU_APP_ID")
    app_secret = env("FEISHU_APP_SECRET")
    if not app_id or not app_secret:
        print("ERROR: set FEISHU_APP_ID and FEISHU_APP_SECRET", file=sys.stderr)
        return 2

    app_token = env("BITABLE_APP_TOKEN", DEFAULT_APP_TOKEN)
    t_log = env("TABLE_LOGISTICS", DEFAULT_TABLE_LOGISTICS)
    t_fee = env("TABLE_FEE", DEFAULT_TABLE_FEE)
    out = Path(env("OUTPUT_PATH", "data.json"))

    print(f"App token: {app_token}")
    token = get_tenant_token(app_id, app_secret)
    print("Got tenant_access_token")

    logistics = list_records(token, app_token, t_log)
    fees = list_records(token, app_token, t_fee)
    print(f"Records: logistics={len(logistics)} fee={len(fees)}")

    if not logistics:
        print("WARN: logistics table empty", file=sys.stderr)

    db = build_db(logistics, fees, app_token)
    out.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {out.resolve()}")
    cur = db["current"]
    fee = cur["fees"]
    print(
        f"reportDate={cur['reportDate']} days={len(cur['days'])} "
        f"deductions={len(fee['deductions'])} rentFees={len(fee['rentFees'])} "
        f"currency={fee['currency']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
