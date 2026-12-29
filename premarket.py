# -*- coding: utf-8 -*-
"""
盤前分析用資料：每天收盤後與隔天清晨各跑一次，輸出 data/premarket/latest.json
=====================================================================
內容（任何一項抓不到都只會少那一項，不會中斷）：
  * market   加權指數、櫃買指數：最近一個交易日收盤、漲跌、成交金額（億元），近 40 日收盤／量、MA5／MA20
  * insti    證交所三大法人買賣金額統計（BFI82U）：自營商（自行買賣／避險）、投信、外資及陸資、外資自營商、合計
  * opt      期交所「選擇權買賣權分計」臺指選擇權（TXO）三大法人：買權／賣權 × 自營商／投信／外資
             交易口數與契約金額（買方、賣方、淨額），未平倉口數與契約金額（買方、賣方、淨額），含前一日比較
  * fut      期交所「期貨契約」臺股期貨（TXF）、小型臺指（MXF）三大法人：多空交易與未平倉口數、金額
  * pcr      臺指選擇權 Put/Call Ratio（成交量、未平倉量）
  * night    台指期近月夜盤（盤後交易時段）收盤與漲跌（清晨那次才有）
  * us       美股與台積電 ADR 前一晚收盤（清晨那次才有）
  * calendar 今天、下一個交易日是否開盤（證交所休市日期表）
金額單位：證交所為「元」換算成「億元」；期交所契約金額原始單位為「千元」，這裡一律換成「億元」。
"""
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import time

import requests

from market_index import fetch_tpex_month, fetch_twse_month

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE_DIR, "data", "premarket")
TZ_NOTE = "Asia/Taipei"

S = requests.Session()
S.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, text/csv, */*",
})


def log(*a):
    print(*a, flush=True)


def http_get(url, params=None, retries=3, sleep=3.0):
    last = None
    for i in range(retries):
        try:
            r = S.get(url, params=params, timeout=30)
            if r.status_code == 200:
                return r
            last = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            last = str(e)
        time.sleep(sleep * (i + 1))
    raise RuntimeError(f"下載失敗 {url} {params}: {last}")


def http_post(url, data, retries=3, sleep=3.0):
    last = None
    for i in range(retries):
        try:
            r = S.post(url, data=data, timeout=60)
            if r.status_code == 200:
                return r
            last = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            last = str(e)
        time.sleep(sleep * (i + 1))
    raise RuntimeError(f"下載失敗 {url} {data}: {last}")


def num(x):
    if x is None:
        return None
    s = re.sub(r"<[^>]+>", "", str(x)).replace(",", "").replace("+", "").strip()
    if s in ("", "-", "--", "---"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_date(s):
    """'115/12/01'、'2026/12/01'、'2026-12-01'、'20261201' → date"""
    s = str(s).strip()
    m = re.match(r"(\d{2,4})[/-](\d{1,2})[/-](\d{1,2})", s) or re.match(r"(\d{4})(\d{2})(\d{2})$", s)
    if not m:
        return None
    y = int(m.group(1))
    if y < 1911:
        y += 1911
    try:
        return dt.date(y, int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def norm(h):
    """欄位名稱只留中英數字，方便比對（去掉空白、括號、單位）"""
    h = re.sub(r"[\(（][^\)）]*[\)）]", "", str(h))
    return re.sub(r"[^\w一-鿿]", "", h).replace("_", "")


def read_csv(raw):
    for enc in ("utf-8-sig", "cp950", "big5"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("cp950", errors="replace")
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    if not rows or "日期" not in "".join(rows[0]):
        raise RuntimeError("期交所回傳格式不是 CSV：" + text[:150].replace("\n", " "))
    head = [norm(h) for h in rows[0]]
    raw_head = [h.strip() for h in rows[0]]
    out = [{head[i]: (r[i].strip() if i < len(r) else "") for i in range(len(head))} for r in rows[1:]]
    return raw_head, out


def pick(row, *keys):
    """依序找欄位（先完全相同，再包含）"""
    for k in keys:
        if k in row:
            return row[k]
    for k in keys:
        for h, v in row.items():
            if k in h:
                return v
    return None


def yi_from_thousand(v):
    return None if v is None else round(v / 1e5, 2)  # 千元 → 億元


def ident(s):
    s = str(s)
    if "自營" in s:
        return "dealer"
    if "投信" in s:
        return "trust"
    if "外資" in s or "外國" in s:
        return "foreign"
    return None


IDENT_NAME = {"dealer": "自營商", "trust": "投信", "foreign": "外資及陸資"}


# ----------------------------------------------------------------------------
# 交易日曆
# ----------------------------------------------------------------------------
def fetch_holidays(year):
    js = http_get("https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule",
                  {"response": "json", "date": f"{year}0101"}).json()
    tables = [(t.get("fields") or [], t.get("data") or []) for t in (js.get("tables") or [])]
    if js.get("data"):
        tables.append((js.get("fields") or [], js["data"]))
    closed = {}
    for f, data in tables:
        for r in data:
            cells = [str(c) for c in r]
            d = next((parse_date(c) for c in cells if parse_date(c)), None)
            if not d or d.year != year:
                continue
            text = " ".join(cells)
            if "開始交易" in text or "最後交易" in text:
                continue  # 封關日、開紅盤日照常交易
            closed[d] = re.sub(r"<[^>]+>", "", cells[0] if not parse_date(cells[0]) else cells[1])[:30]
    if not closed:
        raise RuntimeError("休市日期表沒有資料：" + json.dumps(js, ensure_ascii=False)[:400])
    return closed


def calendar_info(today):
    closed = {}
    src = "證交所休市日期表"
    for y in {today.year, (today + dt.timedelta(days=14)).year}:
        try:
            closed.update(fetch_holidays(y))
        except Exception as e:  # noqa
            log("  休市日期表下載失敗，只用週末判斷：", e)
            src = "僅判斷週末（休市日期表下載失敗）"
        time.sleep(1)

    def is_open(d):
        return d.weekday() < 5 and d not in closed

    nxt = today + dt.timedelta(days=1)
    while not is_open(nxt):
        nxt += dt.timedelta(days=1)
    return {
        "today": today.isoformat(),
        "today_is_trading_day": is_open(today),
        "today_holiday_name": closed.get(today),
        "next_trading_day": nxt.isoformat(),
        "source": src,
    }


# ----------------------------------------------------------------------------
# 加權、櫃買
# ----------------------------------------------------------------------------
def market_section(today):
    out = {}
    months = [dt.date(today.year, today.month, 1)]
    pm = months[0] - dt.timedelta(days=1)
    months.insert(0, dt.date(pm.year, pm.month, 1))
    for key, fn, name in (("twse", fetch_twse_month, "加權指數"), ("tpex", fetch_tpex_month, "櫃買指數")):
        rows = {}
        for m in months:
            try:
                rows.update(fn(http_get, m))
            except Exception as e:  # noqa
                log(f"  {name} {m:%Y-%m} 下載失敗：", e)
        days = sorted(d for d in rows if d <= today and rows[d].get("c") is not None)
        if not days:
            continue
        last = days[-1]
        r = rows[last]
        closes = [rows[d]["c"] for d in days]
        vols = [rows[d].get("v") for d in days]
        prev_v = vols[-2] if len(vols) > 1 else None
        v5 = [v for v in vols[-6:-1] if v]

        def ma(n):
            return round(sum(closes[-n:]) / n, 2) if len(closes) >= n else None

        out[key] = {
            "name": name,
            "date": last.isoformat(),
            "open": r.get("o"), "high": r.get("h"), "low": r.get("l"), "close": r["c"],
            "change": r.get("d"),
            "change_pct": round(r["d"] / (r["c"] - r["d"]) * 100, 2) if r.get("d") is not None else None,
            "value_yi": r.get("v"),
            "value_prev_yi": prev_v,
            "value_avg5_yi": round(sum(v5) / len(v5), 2) if v5 else None,
            "ma5": ma(5), "ma10": ma(10), "ma20": ma(20),
            "high20": max(closes[-20:]), "low20": min(closes[-20:]),
            "recent": [{"date": d.isoformat(), "close": rows[d]["c"], "change": rows[d].get("d"),
                        "value_yi": rows[d].get("v")} for d in days[-10:]],
        }
        log(f"  {name} {last} 收 {r['c']} 漲跌 {r.get('d')} 成交 {r.get('v')} 億")
    return out


# ----------------------------------------------------------------------------
# 證交所三大法人買賣金額
# ----------------------------------------------------------------------------
def insti_section(today):
    for back in range(0, 12):
        d = today - dt.timedelta(days=back)
        if d.weekday() >= 5:
            continue
        try:
            js = http_get("https://www.twse.com.tw/rwd/zh/fund/BFI82U",
                          {"type": "day", "dayDate": d.strftime("%Y%m%d"), "response": "json"}).json()
        except Exception as e:  # noqa
            log("  三大法人下載失敗：", d, e)
            time.sleep(2)
            continue
        time.sleep(1.5)
        data = js.get("data") or []
        fields = js.get("fields") or []
        if not data and js.get("tables"):
            t = js["tables"][0]
            data, fields = t.get("data") or [], t.get("fields") or []
        if not data:
            continue
        nf = [norm(f) for f in fields]

        def col(k, default):
            return next((i for i, f in enumerate(nf) if k in f), default)

        ib, is_, idf = col("買進", 1), col("賣出", 2), col("差額", 3)
        rows = []
        for r in data:
            name = re.sub(r"<[^>]+>", "", str(r[0])).strip()
            b, s, n = num(r[ib]), num(r[is_]), num(r[idf])
            rows.append({"name": name,
                         "buy_yi": round(b / 1e8, 2) if b is not None else None,
                         "sell_yi": round(s / 1e8, 2) if s is not None else None,
                         "net_yi": round(n / 1e8, 2) if n is not None else None})
        log(f"  三大法人 {d}：" + "、".join(f"{x['name']} {x['net_yi']}" for x in rows))
        return {"date": d.isoformat(), "unit": "億元", "rows": rows, "title": js.get("title")}
    return None


# ----------------------------------------------------------------------------
# 期交所
# ----------------------------------------------------------------------------
def _visible(raw):
    t = raw.decode("utf-8", errors="replace")
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", t)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", t).strip()


OPEN_DATA = {"callsAndPutsDateDown": "MarketDataOfMajorInstitutionalTradersDetailsOfCallsAndPutsBytheDate",
             "futContractsDateDown": "MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate"}


def taifex_csv(path, extra, start, end):
    """期交所下載 CSV。結束日超過最新資料日時期交所會回錯誤頁，所以往前退幾天重試；
    都不行再試 multipart 表單，最後改用政府開放資料（只有最近一日）"""
    last = None
    url = "https://www.taifex.com.tw/cht/3/" + path
    for back in range(0, 5):
        e = end - dt.timedelta(days=back)
        if back and e.weekday() >= 5:
            continue
        data = {"queryStartDate": start.strftime("%Y/%m/%d"), "queryEndDate": e.strftime("%Y/%m/%d"), **extra}
        for multipart in (False, True):
            try:
                r = (S.post(url, files={k: (None, v) for k, v in data.items()}, timeout=60) if multipart
                     else http_post(url, data))
                time.sleep(1.5)
                return read_csv(r.content)
            except Exception as ex:  # noqa
                last = f"{e} {'multipart' if multipart else 'form'}：{str(ex)[:80]} {_visible(r.content)[:200] if 'r' in dir() else ''}"
                log("  " + last)
    if path in OPEN_DATA:
        r = http_get("https://www.taifex.com.tw/data_gov/taifex_open_data.asp", {"data_name": OPEN_DATA[path]})
        log("  改用開放資料")
        return read_csv(r.content)
    raise RuntimeError("期交所沒有回傳 CSV；" + (last or ""))


def opt_section(today):
    """選擇權買賣權分計（臺指選擇權）三大法人"""
    head, rows = taifex_csv("callsAndPutsDateDown", {"commodityId": "TXO"},
                            today - dt.timedelta(days=12), today)
    by = {}
    for r in rows:
        prod = pick(r, "商品名稱", "商品")
        if prod and not ("臺指" in prod or "台指" in prod or "TXO" in prod.upper()):
            continue
        d = parse_date(pick(r, "日期"))
        side = pick(r, "買賣權別", "權別")
        who = ident(pick(r, "身份別", "身分別"))
        if not d or not side or not who:
            continue
        cp = "call" if "買" in side or "CALL" in side.upper() else "put"
        rec = {
            "buy_lots": num(pick(r, "買方交易口數")),
            "buy_amt_yi": yi_from_thousand(num(pick(r, "買方交易契約金額"))),
            "sell_lots": num(pick(r, "賣方交易口數")),
            "sell_amt_yi": yi_from_thousand(num(pick(r, "賣方交易契約金額"))),
            "net_lots": num(pick(r, "交易口數買賣淨額", "買賣差額口數")),
            "net_amt_yi": yi_from_thousand(num(pick(r, "交易契約金額買賣淨額", "買賣差額契約金額"))),
            "oi_buy_lots": num(pick(r, "買方未平倉口數")),
            "oi_buy_amt_yi": yi_from_thousand(num(pick(r, "買方未平倉契約金額"))),
            "oi_sell_lots": num(pick(r, "賣方未平倉口數")),
            "oi_sell_amt_yi": yi_from_thousand(num(pick(r, "賣方未平倉契約金額"))),
            "oi_net_lots": num(pick(r, "未平倉口數買賣淨額", "未平倉買賣差額口數")),
            "oi_net_amt_yi": yi_from_thousand(num(pick(r, "未平倉契約金額買賣淨額", "未平倉買賣差額契約金額"))),
        }
        # 期交所原始單位（千元），和網站上看到的數字一致
        for k, keys in (("buy_amt_k", ("買方交易契約金額",)), ("sell_amt_k", ("賣方交易契約金額",)),
                        ("net_amt_k", ("交易契約金額買賣淨額", "買賣差額契約金額")),
                        ("oi_buy_amt_k", ("買方未平倉契約金額",)), ("oi_sell_amt_k", ("賣方未平倉契約金額",)),
                        ("oi_net_amt_k", ("未平倉契約金額買賣淨額", "未平倉買賣差額契約金額"))):
            rec[k] = num(pick(r, *keys))
        by.setdefault(d, {}).setdefault(cp, {})[who] = rec
    if not by:
        raise RuntimeError("選擇權買賣權分計沒有臺指選擇權資料；欄位：" + ",".join(head))
    days = sorted(by)
    last = days[-1]
    prev = days[-2] if len(days) > 1 else None
    for cp in ("call", "put"):
        for who, rec in by[last].get(cp, {}).items():
            p = by.get(prev, {}).get(cp, {}).get(who) if prev else None
            if p:
                for k in ("oi_net_lots", "oi_net_amt_yi", "oi_net_amt_k", "oi_buy_lots", "oi_sell_lots"):
                    if rec.get(k) is not None and p.get(k) is not None:
                        rec[k + "_chg"] = round(rec[k] - p[k], 2)
    f = by[last].get("call", {}).get("foreign", {})
    g = by[last].get("put", {}).get("foreign", {})
    log(f"  選擇權 {last}：外資買權未平倉淨額 {f.get('oi_net_lots')} 口 / {f.get('oi_net_amt_yi')} 億，"
        f"賣權未平倉淨額 {g.get('oi_net_lots')} 口 / {g.get('oi_net_amt_yi')} 億")
    return {"date": last.isoformat(), "prev_date": prev.isoformat() if prev else None,
            "product": "臺指選擇權 TXO", "unit": "口、億元", "fields": head,
            "latest": by[last], "prev": by.get(prev) if prev else None,
            "history": {d.isoformat(): by[d] for d in days[-5:]}}


def fut_section(today):
    out = {}
    for code, name in (("TXF", "臺股期貨"), ("MXF", "小型臺指期貨")):
        try:
            head, rows = taifex_csv("futContractsDateDown", {"commodityId": code},
                                    today - dt.timedelta(days=12), today)
        except Exception as e:  # noqa
            log(f"  {name} 三大法人下載失敗：", e)
            continue
        by = {}
        for r in rows:
            prod = pick(r, "商品名稱", "商品") or ""
            if code == "TXF" and ("小型" in prod or "微型" in prod):
                continue
            if code == "MXF" and "小型" not in prod and "MXF" not in prod.upper():
                continue
            d = parse_date(pick(r, "日期"))
            who = ident(pick(r, "身份別", "身分別"))
            if not d or not who:
                continue
            by.setdefault(d, {})[who] = {
                "long_lots": num(pick(r, "多方交易口數")),
                "short_lots": num(pick(r, "空方交易口數")),
                "net_lots": num(pick(r, "多空交易口數淨額", "多空淨額交易口數")),
                "net_amt_yi": yi_from_thousand(num(pick(r, "多空交易契約金額淨額", "多空淨額交易契約金額"))),
                "oi_long_lots": num(pick(r, "多方未平倉口數")),
                "oi_short_lots": num(pick(r, "空方未平倉口數")),
                "oi_net_lots": num(pick(r, "多空未平倉口數淨額", "多空淨額未平倉口數")),
                "oi_net_amt_yi": yi_from_thousand(num(pick(r, "多空未平倉契約金額淨額", "多空淨額未平倉契約金額"))),
            }
        if not by:
            log(f"  {name}：沒有資料；欄位：", ",".join(head))
            continue
        days = sorted(by)
        last, prev = days[-1], (days[-2] if len(days) > 1 else None)
        for who, rec in by[last].items():
            p = by.get(prev, {}).get(who) if prev else None
            if p and rec.get("oi_net_lots") is not None and p.get("oi_net_lots") is not None:
                rec["oi_net_lots_chg"] = rec["oi_net_lots"] - p["oi_net_lots"]
        out[code] = {"name": name, "date": last.isoformat(), "prev_date": prev.isoformat() if prev else None,
                     "latest": by[last], "fields": head,
                     "history": {d.isoformat(): {w: v.get("oi_net_lots") for w, v in by[d].items()}
                                 for d in days[-5:]}}
        log(f"  {name} {last}：外資未平倉淨額 {by[last].get('foreign', {}).get('oi_net_lots')} 口")
    return out or None


def pcr_section(today):
    head, rows = taifex_csv("pcRatioDown", {}, today - dt.timedelta(days=12), today)
    out = []
    for r in rows:
        d = parse_date(pick(r, "日期"))
        if not d:
            continue
        out.append({"date": d.isoformat(),
                    "put_vol": num(pick(r, "賣權成交量")), "call_vol": num(pick(r, "買權成交量")),
                    "vol_ratio_pct": num(pick(r, "買賣權成交量比率")),
                    "put_oi": num(pick(r, "賣權未平倉量")), "call_oi": num(pick(r, "買權未平倉量")),
                    "oi_ratio_pct": num(pick(r, "買賣權未平倉量比率"))})
    out.sort(key=lambda x: x["date"])
    if not out:
        raise RuntimeError("P/C ratio 沒有資料；欄位：" + ",".join(head))
    log(f"  P/C ratio {out[-1]['date']}：未平倉 {out[-1]['oi_ratio_pct']}%")
    return {"latest": out[-1], "history": out[-5:]}


def night_section(today):
    head, rows = taifex_csv("futDataDown", {"down_type": "1", "commodity_id": "TX"},
                            today - dt.timedelta(days=7), today + dt.timedelta(days=1))
    best = {}
    for r in rows:
        if (pick(r, "契約") or "").strip() != "TX":
            continue
        m = (pick(r, "到期月份", "到期月份週別") or "").strip()
        if not re.fullmatch(r"\d{6}", m):
            continue
        sess = "night" if "盤後" in (pick(r, "交易時段") or "") else "day"
        d = parse_date(pick(r, "交易日期"))
        c = num(pick(r, "收盤價"))
        if not d or c is None:
            continue
        k = (sess, d)
        if k not in best or m < best[k]["month"]:
            best[k] = {"date": d.isoformat(), "month": m, "open": num(pick(r, "開盤價")),
                       "high": num(pick(r, "最高價")), "low": num(pick(r, "最低價")), "close": c,
                       "change": num(pick(r, "漲跌價")), "volume": num(pick(r, "成交量")),
                       "oi": num(pick(r, "未沖銷契約數", "未平倉"))}
    days = sorted(d for s, d in best if s == "day")
    nights = sorted(d for s, d in best if s == "night")
    out = {"day": best[("day", days[-1])] if days else None,
           "night": best[("night", nights[-1])] if nights else None,
           "note": "期交所把夜盤（15:00～隔日 05:00）算在下一個交易日；night.date 是它所屬的交易日"}
    log("  台指期：日盤", out["day"] and out["day"]["close"], "夜盤", out["night"] and out["night"]["close"])
    return out


US = [("^DJI", "道瓊工業"), ("^GSPC", "標普500"), ("^IXIC", "那斯達克"), ("^SOX", "費城半導體"),
      ("TSM", "台積電ADR"), ("^VIX", "VIX恐慌指數"), ("TWD=X", "美元兌台幣"), ("^TNX", "美10年期公債殖利率")]


def us_section():
    out = []
    for sym, name in US:
        try:
            js = http_get("https://query1.finance.yahoo.com/v8/finance/chart/" + requests.utils.quote(sym),
                          {"range": "10d", "interval": "1d"}, retries=2).json()
            res = js["chart"]["result"][0]
            ts = res["timestamp"]
            cl = res["indicators"]["quote"][0]["close"]
            pts = [(t, c) for t, c in zip(ts, cl) if c is not None]
            (t1, c1), (_, c0) = pts[-1], pts[-2]
            out.append({"symbol": sym, "name": name,
                        "date": dt.datetime.fromtimestamp(t1, dt.timezone.utc).date().isoformat(),
                        "close": round(c1, 2), "change": round(c1 - c0, 2),
                        "change_pct": round((c1 / c0 - 1) * 100, 2)})
        except Exception as e:  # noqa
            log(f"  {name} 下載失敗：", e)
        time.sleep(0.8)
    log("  美股：" + "、".join(f"{x['name']} {x['change_pct']}%" for x in out))
    return out or None


# ----------------------------------------------------------------------------
def main():
    os.environ.setdefault("TZ", TZ_NOTE)
    if hasattr(time, "tzset"):
        time.tzset()
    now = dt.datetime.now()
    today = now.date()
    out = {"generated_at": now.strftime("%Y-%m-%d %H:%M"), "timezone": TZ_NOTE}
    steps = [("calendar", lambda: calendar_info(today)),
             ("market", lambda: market_section(today)),
             ("insti", lambda: insti_section(today)),
             ("opt", lambda: opt_section(today)),
             ("fut", lambda: fut_section(today)),
             ("pcr", lambda: pcr_section(today)),
             ("tx", lambda: night_section(today)),
             ("us", us_section)]
    errors = {}
    for key, fn in steps:
        log(f"[{key}]")
        try:
            out[key] = fn()
        except Exception as e:  # noqa
            log("  失敗：", e)
            out[key] = None
            errors[key] = str(e)[:300]
    out["errors"] = errors
    dates = [x for x in ((out.get("market") or {}).get("twse", {}).get("date"),
                         (out.get("insti") or {}).get("date"), (out.get("opt") or {}).get("date")) if x]
    out["session_date"] = max(dates) if dates else None
    os.makedirs(OUT_DIR, exist_ok=True)
    text = json.dumps(out, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, "latest.json"), "w", encoding="utf-8") as f:
        f.write(text)
    if out["session_date"]:
        with open(os.path.join(OUT_DIR, out["session_date"].replace("-", "") + ".json"), "w", encoding="utf-8") as f:
            f.write(text)
    log("[chips_trend]")
    try:  # 看盤頁「籌碼趨勢」柱狀圖用；失敗不影響盤前分析
        import premarket_chips
        premarket_chips.update(out.get("market"))
    except Exception as e:  # noqa
        log("  籌碼趨勢失敗：", e)
    log("輸出 data/premarket/latest.json，資料日", out["session_date"], "失敗項目：", list(errors) or "無")
    if "--print" in sys.argv:
        print(text)


if __name__ == "__main__":
    main()
