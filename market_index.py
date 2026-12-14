# -*- coding: utf-8 -*-
"""
大盤指數每日資料：加權指數、櫃買指數、台指期近月
=================================================
資料來源（免費公開資料）：
  * 加權指數：證交所 FMTQIK（每日收盤指數、漲跌點、成交金額）＋ MI_5MINS_HIST（開高低收）
  * 櫃買指數：櫃買中心 tradingIndex（收盤指數、漲跌、成交金額）＋ inx（開高低收）
  * 台指期近月：期交所「期貨每日交易行情」下載（TX，一般交易時段，最近到期的月合約）

每月抓一次整月資料，快取在 data/index/{twse,tpex,tx}.csv，之後每天只重抓當月。
輸出 docs/market.json：
  {"date": "YYYY-MM-DD",
   "twse": {"name": "加權指數", "t": [...], "o": [...], "h": [...], "l": [...], "c": [...], "v": [...], "d": [...]},
   "tpex": {...}, "tx": {..., "m": [契約月份...]}}
  v：加權／櫃買 = 成交金額（億元）；台指期 = 成交量（口）。d = 官方公布的漲跌點數。
任何一個來源失敗都不會讓整個選股程式中斷，只會少那一個指數。
"""
import csv
import datetime as dt
import io
import json
import os
import re
import time

import pandas as pd

INDEX_COLS = ["date", "o", "h", "l", "c", "v", "d", "m"]
NAMES = {"twse": "加權指數", "tpex": "櫃買指數", "tx": "台指期近月"}


def _num(x):
    if x is None:
        return None
    s = re.sub(r"<[^>]+>", "", str(x)).replace(",", "").replace("+", "").strip()
    if s in ("", "-", "--", "---"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _roc_date(s):
    """'115/12/01' 或 '2026/12/01' → date"""
    m = re.match(r"\s*(\d{2,4})[/-](\d{1,2})[/-](\d{1,2})", str(s))
    if not m:
        return None
    y = int(m.group(1))
    if y < 1911:
        y += 1911
    return dt.date(y, int(m.group(2)), int(m.group(3)))


def _col(fields, *keys):
    for k in keys:
        for i, f in enumerate(fields):
            if k in str(f):
                return i
    return None


def _tables(js):
    """證交所／櫃買中心 JSON 各種版本的表格 → [(fields, rows)]"""
    out = [(t.get("fields") or [], t.get("data") or []) for t in (js.get("tables") or [])]
    if js.get("fields"):
        out.append((js["fields"], js.get("data") or []))
    if js.get("aaData"):
        out.append(([], js["aaData"]))
    return out


# ----------------------------------------------------------------------------
# 加權指數（證交所）
# ----------------------------------------------------------------------------
def fetch_twse_month(http_get, month):
    ymd = month.strftime("%Y%m01")
    rows = {}
    js = http_get("https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK",
                  {"date": ymd, "response": "json"}).json()
    for f, data in _tables(js):
        ic, iv, id_ = _col(f, "加權股價指數", "指數"), _col(f, "成交金額"), _col(f, "漲跌")
        if ic is None:
            continue
        for r in data:
            d = _roc_date(r[0])
            if d:
                v = _num(r[iv]) if iv is not None else None
                rows[d] = {"c": _num(r[ic]), "v": round(v / 1e8, 2) if v else None,
                           "d": _num(r[id_]) if id_ is not None else None}
    time.sleep(1.5)
    try:  # 開高低（拿不到就只有收盤）
        js = http_get("https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST",
                      {"date": ymd, "response": "json"}).json()
        for f, data in _tables(js):
            io_, ih, il = _col(f, "開盤"), _col(f, "最高"), _col(f, "最低")
            if io_ is None:
                continue
            for r in data:
                d = _roc_date(r[0])
                if d in rows:
                    rows[d].update(o=_num(r[io_]), h=_num(r[ih]), l=_num(r[il]))
    except Exception as e:  # noqa
        print("  加權指數開高低下載失敗：", e)
    time.sleep(1.5)
    return rows


# ----------------------------------------------------------------------------
# 櫃買指數（櫃買中心）
# ----------------------------------------------------------------------------
def fetch_tpex_month(http_get, month):
    rows = {}
    js = None
    try:
        js = http_get("https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingIndex",
                      {"date": month.strftime("%Y/%m/01"), "response": "json"}, retries=2).json()
    except Exception as e:  # noqa
        print("  櫃買指數（新版）下載失敗，改用舊版：", e)
    if not js or not any(d for _, d in _tables(js)):
        js = http_get("https://www.tpex.org.tw/web/stock/aftertrading/daily_trading_index/st41_result.php",
                      {"l": "zh-tw", "d": f"{month.year - 1911}/{month:%m}"}, retries=2).json()
    for f, data in _tables(js):
        # 欄位：日期、成交股數(仟股)、金額(仟元)、筆數、櫃買指數、漲/跌
        ic, iv, id_ = _col(f, "指數"), _col(f, "金額"), _col(f, "漲")
        if not f:
            ic, iv, id_ = 4, 2, 5
        if ic is None:
            continue
        unit = 1e5 if (iv is not None and f and "仟" in str(f[iv])) or not f else 1e8
        for r in data:
            d = _roc_date(r[0])
            if d and len(r) > ic:
                v = _num(r[iv]) if iv is not None else None
                rows[d] = {"c": _num(r[ic]), "v": round(v / unit, 2) if v else None,
                           "d": _num(r[id_]) if id_ is not None and len(r) > id_ else None}
    time.sleep(1.5)
    try:  # 開高低
        js = None
        try:
            js = http_get("https://www.tpex.org.tw/www/zh-tw/indexInfo/inx",
                          {"date": month.strftime("%Y/%m/01"), "response": "json"}, retries=2).json()
        except Exception:  # noqa
            pass
        if not js or not any(d for _, d in _tables(js)):
            js = http_get("https://www.tpex.org.tw/web/stock/iNdex_info/inxh/Inx_result.php",
                          {"l": "zh-tw", "d": f"{month.year - 1911}/{month:%m}"}, retries=2).json()
        for f, data in _tables(js):
            io_, ih, il = (_col(f, "開"), _col(f, "高"), _col(f, "低")) if f else (1, 2, 3)
            if io_ is None:
                continue
            for r in data:
                d = _roc_date(r[0])
                if d in rows and len(r) > max(io_, ih, il):
                    rows[d].update(o=_num(r[io_]), h=_num(r[ih]), l=_num(r[il]))
    except Exception as e:  # noqa
        print("  櫃買指數開高低下載失敗：", e)
    time.sleep(1.5)
    return rows


# ----------------------------------------------------------------------------
# 台指期近月（期交所）
# ----------------------------------------------------------------------------
def fetch_tx_range(session, start, end):
    r = session.post("https://www.taifex.com.tw/cht/3/futDataDown",
                     data={"down_type": "1", "commodity_id": "TX",
                           "queryStartDate": start.strftime("%Y/%m/%d"),
                           "queryEndDate": end.strftime("%Y/%m/%d")}, timeout=60)
    r.raise_for_status()
    raw = r.content
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("big5", errors="replace")
    rd = list(csv.reader(io.StringIO(text)))
    if not rd or "交易日期" not in "".join(rd[0]):
        raise RuntimeError("期交所回傳格式不是 CSV：" + text[:120].replace("\n", " "))
    f = [x.strip() for x in rd[0]]
    i_date, i_ct, i_m = _col(f, "交易日期"), _col(f, "契約"), _col(f, "到期月份")
    i_o, i_h, i_l, i_c = _col(f, "開盤"), _col(f, "最高"), _col(f, "最低"), _col(f, "收盤")
    i_d, i_v, i_s = _col(f, "漲跌價"), _col(f, "成交量"), _col(f, "交易時段")
    best = {}
    for r in rd[1:]:
        if len(r) <= max(i_c, i_v):
            continue
        if r[i_ct].strip() != "TX":
            continue
        if i_s is not None and len(r) > i_s and r[i_s].strip() not in ("一般", ""):
            continue  # 只要日盤（一般交易時段）
        m = r[i_m].strip()
        if not re.fullmatch(r"\d{6}", m):
            continue  # 排除價差單（202612/202701）與週選（W）
        d = _roc_date(r[i_date])
        c = _num(r[i_c])
        if d is None or c is None:
            continue
        if d not in best or m < best[d]["m"]:
            best[d] = {"o": _num(r[i_o]), "h": _num(r[i_h]), "l": _num(r[i_l]), "c": c,
                       "v": _num(r[i_v]), "d": _num(r[i_d]) if i_d is not None else None, "m": m}
    return best


# ----------------------------------------------------------------------------
# 快取與輸出
# ----------------------------------------------------------------------------
def _load_cache(path):
    if not os.path.exists(path):
        return {}
    df = pd.read_csv(path, dtype={"m": str})
    out = {}
    for r in df.to_dict("records"):
        d = dt.date.fromisoformat(str(r["date"]))
        out[d] = {k: (None if pd.isna(r.get(k)) else r.get(k)) for k in INDEX_COLS[1:]}
    return out


def _save_cache(path, rows):
    df = pd.DataFrame([{"date": d.isoformat(), **{k: v.get(k) for k in INDEX_COLS[1:]}}
                       for d, v in sorted(rows.items())], columns=INDEX_COLS)
    df.to_csv(path, index=False, encoding="utf-8")


def _months(start, end):
    m = dt.date(start.year, start.month, 1)
    while m <= end:
        yield m
        m = dt.date(m.year + (m.month == 12), m.month % 12 + 1, 1)


def update_market(data_dir, http_get, session, end_date, n_days=120, keep_days=400):
    """更新三個指數的快取並回傳 market.json 內容"""
    idx_dir = os.path.join(data_dir, "index")
    os.makedirs(idx_dir, exist_ok=True)
    today = dt.date.today()
    first_needed = end_date - dt.timedelta(days=int(n_days * 1.6) + 10)
    out = {}
    for key in ("twse", "tpex", "tx"):
        path = os.path.join(idx_dir, f"{key}.csv")
        rows = _load_cache(path)
        # 快取已涵蓋的月份就不重抓；最後一筆所在月份（可能還沒抓完）與之後的月份要重抓
        start = max(rows) if rows and min(rows) <= first_needed + dt.timedelta(days=31) else first_needed
        print(f"  {NAMES[key]}：下載 {start:%Y-%m} ～ {end_date:%Y-%m}")
        for m in _months(start, end_date):
            m_end = min(dt.date(m.year + (m.month == 12), m.month % 12 + 1, 1) - dt.timedelta(days=1), end_date)
            try:
                if key == "twse":
                    got = fetch_twse_month(http_get, m)
                elif key == "tpex":
                    got = fetch_tpex_month(http_get, m)
                else:
                    got = fetch_tx_range(session, m, m_end)
                    time.sleep(1.5)
                rows.update({d: v for d, v in got.items() if d <= end_date})
            except Exception as e:  # noqa
                print(f"  {NAMES[key]} {m:%Y-%m} 下載失敗：", e)
        rows = {d: v for d, v in rows.items() if d >= today - dt.timedelta(days=keep_days)}
        if rows:
            _save_cache(path, rows)
        days = sorted(d for d in rows if d <= end_date)[-n_days:]
        if not days:
            continue
        s = {"name": NAMES[key], "t": [d.isoformat() for d in days]}
        for k in ("o", "h", "l", "c", "v", "d"):
            s[k] = [None if rows[d].get(k) is None else round(float(rows[d][k]), 2) for d in days]
        if key == "tx":
            s["v"] = [None if v is None else int(v) for v in s["v"]]
            s["m"] = [rows[d].get("m") for d in days]
        out[key] = s
    dates = [s["t"][-1] for s in out.values()]
    return {"date": max(dates) if dates else None, **out}


def write_market_json(site_dir, data_dir, http_get, session, end_date):
    print("下載大盤指數（加權、櫃買、台指期近月）...")
    try:
        mk = update_market(data_dir, http_get, session, end_date)
    except Exception as e:  # noqa
        print("  大盤指數更新失敗：", e)
        return
    with open(os.path.join(site_dir, "market.json"), "w", encoding="utf-8") as f:
        json.dump(mk, f, ensure_ascii=False, separators=(",", ":"))
    for k in ("twse", "tpex", "tx"):
        s = mk.get(k)
        if s:
            print(f"  {s['name']} {s['t'][-1]} 收 {s['c'][-1]} 量 {s['v'][-1]}（{len(s['t'])} 天）")
        else:
            print(f"  {NAMES[k]}：沒有資料")
