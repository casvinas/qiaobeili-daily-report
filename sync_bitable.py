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
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

TZ = timezone(timedelta(hours=8))
FEISHU_BASE = "https://open.feishu.cn/open-apis"
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MMDD_RE = re.compile(r"^(\d{1,2})[./-](\d{1,2})$")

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


def infer_mmdd_date(mmdd: str, ref: datetime) -> datetime | None:
    """MM.DD 跨年推断（规则 B）：在 {ref.year-1, ref.year, ref.year+1} 中
    选离 ref 最近的年份；相对 ref 落在未来超过 45 天的候选重罚。
    例：ref=2027-01-01 → 12.31=2026-12-31，01.01=2027-01-01。"""
    s = str(mmdd or "").strip().replace("/", ".")
    m = MMDD_RE.match(s)
    if not m:
        return None
    mm, dd = int(m.group(1)), int(m.group(2))
    best: datetime | None = None
    best_score: float | None = None
    for y in (ref.year - 1, ref.year, ref.year + 1):
        try:
            cand = datetime(y, mm, dd, tzinfo=TZ)
        except ValueError:
            continue
        delta = (cand.date() - ref.date()).days
        score = abs(delta) + (10000 if delta > 45 else 0)
        if best_score is None or score < best_score:
            best, best_score = cand, score
    return best


def iso_to_dt(iso: str) -> datetime | None:
    try:
        return datetime.strptime(str(iso)[:10], "%Y-%m-%d").replace(tzinfo=TZ)
    except Exception:
        return None


def parse_date_iso(v, ref: datetime | None = None) -> str:
    """返回 YYYY-MM-DD（完整日期优先；MM.DD 按规则 B 跨年推断），失败返回 ""。"""
    if v is None or v == "":
        return ""
    if isinstance(v, (int, float)):
        ms = int(v)
        if ms > 10**12:
            ms = ms // 1000
        return datetime.fromtimestamp(ms, tz=TZ).strftime("%Y-%m-%d")
    if isinstance(v, str):
        s = v.strip()
        if ISO_RE.match(s):
            return s[:10]
        if len(s) >= 10 and s[4] == "-" and s[7] == "-":
            return s[:10] if ISO_RE.match(s[:10]) else ""
        dt = infer_mmdd_date(s, ref or datetime.now(tz=TZ))
        if dt:
            return dt.strftime("%Y-%m-%d")
        return ""
    return ""


def short_from_iso(iso: str) -> str:
    if not iso or len(iso) < 10:
        return iso
    p = iso.split("-")
    return f"{p[1]}.{p[2]}"


WINDOW_DAYS = 7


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
        raw_total = int(field_num(f.get("运单总数")))
        tracked = int(field_num(f.get("有轨迹")))
        untracked = int(field_num(f.get("未轨迹")))
        draft = int(field_num(f.get("草稿待提交")))
        canceled = int(field_num(f.get("已取消")))
        # 「未知-美客多」不计入任何统计（当不存在）：
        # 总数 = 有轨迹 + 未轨迹 + 草稿 + 取消（与运单总数字段是否含未知无关）
        total = tracked + untracked + draft + canceled
        if total <= 0:
            total = raw_total  # 分项未填时退回原始总数
        # 规则 A：完整日期优先，保留 YYYY-MM-DD
        iso = parse_date_iso(f.get("日期"))
        if not iso:
            continue
        date_s = short_from_iso(iso)
        days.append(
            {
                "date": date_s,
                "date_iso": iso,
                "total": total,
                "tracked": tracked,
                "untracked": untracked,
                "draft": draft,
                "canceled": canceled,
            }
        )

    # 按真实日期升序（不是 MM.DD 字符串比较）
    days.sort(key=lambda d: d["date_iso"])

    # 7 天窗口：锚点 = 列表内最大真实日期（规则 C）
    days = last_n_days(
        days,
        lambda d: iso_to_dt(d.get("date_iso") or ""),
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
        if not iso or amount == 0:
            continue
        short = short_from_iso(iso)
        note = field_text(f.get("备注"))
        if "仓租" in typ:
            rent_fees.append({"date": short, "date_iso": iso, "amount": amount, **({"note": note} if note else {})})
        else:
            # 出库扣费（默认/空类型按出库处理）
            deductions.append({"date": short, "date_iso": iso, "amount": amount})

    deductions.sort(key=lambda x: x.get("date_iso") or "")
    rent_fees.sort(key=lambda x: x.get("date_iso") or "")

    # 7 天窗口锚点 = 所有真实日期的最大值（规则 C，禁止 MM.DD 字符串 max / now.year）
    cand_iso = [d["date_iso"] for d in days if d.get("date_iso")]
    cand_iso += [x["date_iso"] for x in deductions + rent_fees if x.get("date_iso")]
    if cand_iso:
        anchor_iso = max(cand_iso)
        anchor_dt = iso_to_dt(anchor_iso)
        if anchor_dt:
            cut = anchor_dt - timedelta(days=WINDOW_DAYS - 1)

            def _in7(item, _anchor=anchor_dt, _cut=cut):
                i = item.get("date_iso") or ""
                dt = iso_to_dt(i)
                if dt is None:
                    dt = infer_mmdd_date(item.get("date") or "", _anchor)
                return dt is not None and _cut <= dt <= _anchor

            deductions = [x for x in deductions if _in7(x)]
            rent_fees = [x for x in rent_fees if _in7(x)]

    deductions = _dedupe(deductions)
    rent_fees = _dedupe(rent_fees)

    # --- history: 当日运单量 = 物流表该日「运单总数」，不做跨日累加 ---
    history = []
    for d in days:
        day_iso = d["date_iso"]
        day_dt = iso_to_dt(day_iso)

        def _fee_sum(lst, _day_iso=day_iso, _day_dt=day_dt):
            s = 0.0
            for x in lst:
                fi = x.get("date_iso") or ""
                fdt = iso_to_dt(fi)
                if fdt is None and _day_dt is not None:
                    fdt = infer_mmdd_date(x.get("date") or "", _day_dt)
                    fi = fdt.strftime("%Y-%m-%d") if fdt else ""
                if fi and fi <= _day_iso:
                    s += x["amount"]
            return s

        # spent: 截至该日的费用累计（出库 + 仓租），按真实日期比较（跨年安全）
        spent = _fee_sum(deductions) + _fee_sum(rent_fees)
        history.append(
            {
                # 规则 E：history.date 必须是正确 YYYY-MM-DD
                "date": day_iso,
                # 与多维表【运单总数】一致：仅当天，不累计
                "total": d["total"],
                "tracked": d["tracked"],
                "untracked": d["untracked"],
                "draft": d["draft"],
                "canceled": d["canceled"],
                "spent": int(spent) if abs(spent - int(spent)) < 1e-6 else spent,
            }
        )
    history.reverse()
    # 历史日报只保留最近 7 天
    history = history[:WINDOW_DAYS]

    # 规则 E：reportDate = 窗口内最新一天（真实日期）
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
