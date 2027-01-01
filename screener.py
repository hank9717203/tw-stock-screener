# -*- coding: utf-8 -*-
"""
台股（上市＋上櫃）條件選股程式
================================
資料來源（皆為免費公開資料，不需帳號）：
  * 上市日K：台灣證券交易所 TWSE  MI_INDEX（每日全市場收盤行情）
  * 上櫃日K：證券櫃檯買賣中心 TPEx 上櫃股票每日收盤行情
  * 大盤指數：加權指數、櫃買指數、台指期近月的每日開高低收與成交量（見 market_index.py）
  * 大戶持股：臺灣集中保管結算所 TDCC 集保戶股權分散表（每週五資料，opendata 1-5）
               上週資料則從 TDCC「股權分散表查詢」網頁逐檔查詢（只查通過技術面的候選股）

使用方式：
  pip install pandas requests
  python screener.py                # 用最新交易日篩選
  python screener.py --date 20261207
  python screener.py --help         # 看所有可調參數

第一次執行會下載約 180 個交易日的全市場日K（約 15~25 分鐘，為避免被交易所封鎖有刻意放慢），
之後會存在 ./data 資料夾，每天只需下載新的一天，幾十秒即可完成。
"""
import argparse
import datetime as dt
import io
import json
import os
import re
import sys
import time

import numpy as np
import pandas as pd
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DAILY_DIR = os.path.join(DATA_DIR, "daily")
TDCC_DIR = os.path.join(DATA_DIR, "tdcc")
CHIPS_DIR = os.path.join(DATA_DIR, "chips")
OUT_DIR = os.path.join(BASE_DIR, "output")
for d in (DAILY_DIR, TDCC_DIR, CHIPS_DIR, OUT_DIR):
    os.makedirs(d, exist_ok=True)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)

COLS = ["code", "name", "open", "high", "low", "close", "volume"]  # volume 單位：股


# ----------------------------------------------------------------------------
# 共用工具
# ----------------------------------------------------------------------------
def to_num(x):
    if x is None:
        return np.nan
    s = str(x).replace(",", "").replace("X", "").strip()
    if s in ("", "--", "---", "----", "-", "除權息", "除息", "除權"):
        return np.nan
    try:
        return float(s)
    except ValueError:
        return np.nan


def http_get(url, params=None, retries=3, sleep=3.0):
    last = None
    for i in range(retries):
        try:
            r = SESSION.get(url, params=params, timeout=30)
            if r.status_code == 200:
                return r
            last = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            last = str(e)
        time.sleep(sleep * (i + 1))
    raise RuntimeError(f"下載失敗 {url} {params}: {last}")


def pick_col(fields, *keys):
    for k in keys:
        for i, f in enumerate(fields):
            if k in str(f):
                return i
    return None


def rows_to_df(fields, rows, code_k, name_k, open_k, high_k, low_k, close_k, vol_k):
    idx = [pick_col(fields, *code_k), pick_col(fields, *name_k), pick_col(fields, *open_k),
           pick_col(fields, *high_k), pick_col(fields, *low_k), pick_col(fields, *close_k),
           pick_col(fields, *vol_k)]
    if any(i is None for i in idx):
        return None
    out = []
    for r in rows:
        try:
            out.append([str(r[idx[0]]).strip(), str(r[idx[1]]).strip()] +
                       [to_num(r[i]) for i in idx[2:]])
        except IndexError:
            continue
    return pd.DataFrame(out, columns=COLS)


# ----------------------------------------------------------------------------
# 上市（TWSE）
# ----------------------------------------------------------------------------
def fetch_twse(date):
    url = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
    r = http_get(url, {"date": date.strftime("%Y%m%d"), "type": "ALLBUT0999", "response": "json"})
    js = r.json()
    if js.get("stat") != "OK":
        return pd.DataFrame(columns=COLS)  # 非交易日
    tables = js.get("tables") or []
    # 舊版格式 fieldsN / dataN
    for k in list(js.keys()):
        m = re.match(r"fields(\d+)$", k)
        if m:
            tables.append({"fields": js[k], "data": js.get("data" + m.group(1), [])})
    for t in tables:
        f = t.get("fields") or []
        if "證券代號" in f and "收盤價" in f:
            return rows_to_df(f, t.get("data") or [], ["證券代號"], ["證券名稱"], ["開盤價"],
                              ["最高價"], ["最低價"], ["收盤價"], ["成交股數"])
    return pd.DataFrame(columns=COLS)


# ----------------------------------------------------------------------------
# 上櫃（TPEx）—— 新版網站 API，失敗再試舊版
# ----------------------------------------------------------------------------
def fetch_tpex(date):
    roc = f"{date.year - 1911}/{date:%m/%d}"
    errors = []
    # 新版
    try:
        r = http_get("https://www.tpex.org.tw/www/zh-tw/afterTrading/otc",
                     {"date": date.strftime("%Y/%m/%d"), "type": "EW", "response": "json"}, retries=2)
        js = r.json()
        for t in js.get("tables") or []:
            f = t.get("fields") or []
            if any("代號" in str(x) for x in f):
                rows = t.get("data") or []
                if not rows:
                    return pd.DataFrame(columns=COLS)
                df = rows_to_df(f, rows, ["代號"], ["名稱"], ["開盤"], ["最高"], ["最低"],
                                ["收盤"], ["成交股數", "成交量"])
                if df is not None:
                    return df
        if js.get("tables") is not None and all(not t.get("data") for t in js["tables"]):
            return pd.DataFrame(columns=COLS)
    except Exception as e:  # noqa
        errors.append(f"new:{e}")
    # 舊版
    try:
        r = http_get("https://www.tpex.org.tw/web/stock/aftertrading/otc_quotes_no1430/stk_wn1430_result.php",
                     {"l": "zh-tw", "d": roc, "se": "EW"}, retries=2)
        js = r.json()
        t0 = (js.get("tables") or [{}])[0]
        rows = js.get("aaData") or t0.get("data") or []
        if not rows:
            return pd.DataFrame(columns=COLS)
        if t0.get("fields"):
            df = rows_to_df(t0["fields"], rows, ["代號"], ["名稱"], ["開盤"], ["最高"], ["最低"],
                            ["收盤"], ["成交股數", "成交量"])
            if df is not None:
                return df
        # 欄位順序：代號 名稱 收盤 漲跌 開盤 最高 最低 均價 成交股數 ...
        out = [[str(x[0]).strip(), str(x[1]).strip(), to_num(x[4]), to_num(x[5]), to_num(x[6]),
                to_num(x[2]), to_num(x[8])] for x in rows]
        return pd.DataFrame(out, columns=COLS)
    except Exception as e:  # noqa
        errors.append(f"old:{e}")
    raise RuntimeError("TPEx 下載失敗：" + " | ".join(errors))


# ----------------------------------------------------------------------------
# 日K快取
# ----------------------------------------------------------------------------
def load_day(market, date, force=False):
    path = os.path.join(DAILY_DIR, f"{market}_{date:%Y%m%d}.csv")
    if os.path.exists(path) and not force:
        df = pd.read_csv(path, dtype={"code": str})
        return df
    df = fetch_twse(date) if market == "twse" else fetch_tpex(date)
    # 今天（盤後資料可能還沒出來）的空結果不快取
    if len(df) or date < dt.date.today():
        df.to_csv(path, index=False, encoding="utf-8-sig")
    time.sleep(SLEEP)
    return df


# ----------------------------------------------------------------------------
# 籌碼：三大法人買賣超、融資融券餘額（單位：張）
# ----------------------------------------------------------------------------
CHIP_COLS = ["code", "f", "t", "d", "mb", "sb"]  # 外資、投信、自營商買賣超；融資餘額、融券餘額


def _lots(x):
    v = to_num(x)
    return v / 1000.0 if not np.isnan(v) else np.nan


def fetch_chips_twse(date):
    ds = date.strftime("%Y%m%d")
    js = http_get("https://www.twse.com.tw/rwd/zh/fund/T86",
                  {"date": ds, "selectType": "ALLBUT0999", "response": "json"}).json()
    if js.get("stat") != "OK" or not js.get("data"):
        return None
    f = js["fields"]
    i_f, i_fd = f.index("外陸資買賣超股數(不含外資自營商)"), f.index("外資自營商買賣超股數")
    i_t, i_d = f.index("投信買賣超股數"), f.index("自營商買賣超股數")
    inst = {str(r[0]).strip(): [_lots(r[i_f]) + _lots(r[i_fd]), _lots(r[i_t]), _lots(r[i_d])] for r in js["data"]}
    time.sleep(SLEEP)
    js = http_get("https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN",
                  {"date": ds, "selectType": "ALL", "response": "json"}).json()
    marg = {}
    for t in js.get("tables") or []:
        fl = t.get("fields") or []
        if fl[:2] == ["代號", "名稱"] and len(fl) >= 13:
            # 0 代號 1 名稱 2-7 融資(買進 賣出 現金償還 前日餘額 今日餘額 限額) 8-13 融券(...)
            marg = {str(r[0]).strip(): [to_num(r[6]), to_num(r[12])] for r in t.get("data") or []}
    return _chips_df(inst, marg)


def fetch_chips_tpex(date):
    d = date.strftime("%Y/%m/%d")
    js = http_get("https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade",
                  {"type": "Daily", "sect": "EW", "date": d, "response": "json"}).json()
    rows = ((js.get("tables") or [{}])[0].get("data")) or []
    if not rows:
        return None
    # 0 代號 1 名稱 2-4 外資(不含自營) 5-7 外資自營 8-10 外資合計 11-13 投信 14-16 自營(自行) 17-19 自營(避險) 20-22 自營合計 23 三大法人合計
    inst = {str(r[0]).strip(): [_lots(r[10]), _lots(r[13]), _lots(r[22])] for r in rows if len(r) >= 24}
    time.sleep(SLEEP)
    js = http_get("https://www.tpex.org.tw/www/zh-tw/margin/balance",
                  {"date": d, "response": "json"}).json()
    t = (js.get("tables") or [{}])[0]
    fl = t.get("fields") or []
    marg = {}
    if "資餘額" in fl and "券餘額" in fl:
        im, isb = fl.index("資餘額"), fl.index("券餘額")
        marg = {str(r[0]).strip(): [to_num(r[im]), to_num(r[isb])] for r in t.get("data") or []}
    return _chips_df(inst, marg)


def _chips_df(inst, marg):
    codes = sorted(set(inst) | set(marg))
    rows = [[c] + inst.get(c, [np.nan] * 3) + marg.get(c, [np.nan] * 2) for c in codes]
    return pd.DataFrame(rows, columns=CHIP_COLS)


def load_chips(market, date):
    """讀取（或下載）某日籌碼；失敗時回傳 None，不影響價格資料。"""
    path = os.path.join(CHIPS_DIR, f"{market}_{date:%Y%m%d}.csv")
    if os.path.exists(path):
        return pd.read_csv(path, dtype={"code": str})
    try:
        df = fetch_chips_twse(date) if market == "twse" else fetch_chips_tpex(date)
    except Exception as e:  # noqa
        print(f"  籌碼資料下載失敗 {market} {date}: {e}")
        return None
    time.sleep(SLEEP)
    if df is None:
        return None
    # 融資券資料約晚上 9 點後才公布；當天資料不完整時先用，但不存檔，下次再抓
    complete = df["mb"].notna().any() and df["f"].notna().any()
    if complete or date < dt.date.today() - dt.timedelta(days=3):
        df.to_csv(path, index=False, encoding="utf-8-sig")
    return df


def build_history(end_date, n_days, chips=True):
    """往回抓直到湊滿 n_days 個交易日。回傳長表 (date, market, code, name, OHLCV)。"""
    frames, got, d, misses = [], 0, end_date, 0
    print(f"讀取日K資料（需要 {n_days} 個交易日，已快取者直接讀檔）...")
    while got < n_days and misses < 30:
        if d.weekday() < 5:
            t = load_day("twse", d)
            if len(t):
                o = load_day("tpex", d)
                t["market"], o["market"] = "上市", "上櫃"
                day = pd.concat([t, o], ignore_index=True)
                if chips:
                    cs = [c for c in (load_chips("twse", d), load_chips("tpex", d)) if c is not None]
                    if cs:
                        cdf = pd.concat(cs, ignore_index=True).drop_duplicates("code")
                        day = day.merge(cdf, on="code", how="left")
                day["date"] = pd.Timestamp(d)
                frames.append(day)
                got += 1
                misses = 0
                if got % 10 == 0:
                    print(f"  已取得 {got}/{n_days} 個交易日（目前到 {d}）")
            else:
                misses += 1
        d -= dt.timedelta(days=1)
    if not frames:
        raise RuntimeError("抓不到任何日K資料，請檢查網路")
    out = pd.concat(frames, ignore_index=True)
    for c in CHIP_COLS[1:]:
        if c not in out.columns:
            out[c] = np.nan
    return out


# ----------------------------------------------------------------------------
# 技術指標
# ----------------------------------------------------------------------------
def kd(high, low, close, n=9):
    ll = low.rolling(n, min_periods=n).min()
    hh = high.rolling(n, min_periods=n).max()
    rsv = ((close - ll) / (hh - ll) * 100).where(hh > ll, 50.0)
    k = np.full(len(close), np.nan)
    d = np.full(len(close), np.nan)
    pk, pd_ = 50.0, 50.0
    for i, v in enumerate(rsv.values):
        if np.isnan(v):
            continue
        pk = pk * 2 / 3 + v / 3
        pd_ = pd_ * 2 / 3 + pk / 3
        k[i], d[i] = pk, pd_
    return pd.Series(k, index=close.index), pd.Series(d, index=close.index)


def macd(close, fast=12, slow=26, sig=9):
    dif = close.ewm(span=fast, adjust=False).mean() - close.ewm(span=slow, adjust=False).mean()
    dea = dif.ewm(span=sig, adjust=False).mean()
    return dif, dea, dif - dea  # 柱狀體 (OSC)：>0 紅柱、<0 綠柱


def run_count(cond):
    """連續成立天數（今天不成立 = 0）。"""
    cond = cond.fillna(False).astype(bool)
    grp = (~cond).cumsum()
    return cond.groupby(grp).cumsum().astype(int)


def _tick(p):
    return 0.01 if p < 10 else 0.05 if p < 50 else 0.1 if p < 100 else 0.5 if p < 500 else 1 if p < 1000 else 5


def limit_prices(prev):
    """依前日收盤算漲停價、跌停價（±10%，漲停無條件捨去、跌停無條件進位到升降單位）。"""
    up, dn = prev * 1.1, prev * 0.9
    tu, td = _tick(up), _tick(dn)
    return round(np.floor(up / tu + 1e-6) * tu, 2), round(np.ceil(dn / td - 1e-6) * td, 2)


def limit_flag(c, h, l, prevC):
    """1 = 收漲停、-1 = 收跌停、0 = 都不是。除權息日參考價不是前日收盤，所以另外用「漲跌幅 ≥ 9.5% 且收在最高/最低」當備援。"""
    out = np.zeros(len(c), dtype=int)
    for i, (cc, hh, ll, pc) in enumerate(zip(c, h, l, prevC)):
        if np.isnan(cc) or np.isnan(pc) or pc <= 0:
            continue
        lu, ld = limit_prices(pc)
        chg = cc / pc - 1
        if cc >= lu - 1e-6 or (chg >= 0.095 and cc >= hh - 1e-6):
            out[i] = 1
        elif cc <= ld + 1e-6 or (chg <= -0.095 and cc <= ll + 1e-6):
            out[i] = -1
    return pd.Series(out, index=c.index)


def metrics_frame(g):
    """g: 單一股票依日期排序的日K。回傳每一天的全部指標（選股與回測共用同一套計算）。"""
    c, h, l, o = g["close"], g["high"], g["low"], g["open"].fillna(g["close"])
    v = g["volume"] / 1000.0  # 張
    ma5, ma10 = c.rolling(5).mean(), c.rolling(10).mean()
    ma20, ma60, ma120 = c.rolling(20).mean(), c.rolling(60).mean(), c.rolling(120).mean()
    vma20_prev = v.shift(1).rolling(20).mean()
    k, d = kd(h, l, c)
    dif, dea, hist = macd(c)
    prevC = c.shift(1)
    rng = h - l
    pos = ((c - l) / rng).where(rng > 0, (c >= prevC).astype(float))
    m = pd.DataFrame(index=g.index)
    m["close"] = c
    m["chg"] = (c / prevC - 1) * 100
    m["vol"] = v
    m["ry"] = (v / v.shift(1)).replace([np.inf], 999.0)
    m["r20"] = (v / vma20_prev).replace([np.inf], 999.0)
    m["pos"] = pos * 100
    m["ma20s"] = (ma20 / ma20.shift(5) - 1) * 100
    m["a60"] = run_count(c > ma60)
    m["d120"] = (c / ma120 - 1) * 100
    m["hist"] = hist
    m["shrink"] = run_count((hist < 0) & (hist > hist.shift(1)))
    m["K"], m["D"] = k, d
    cross = (k > d) & (k.shift(1) <= d.shift(1))
    idx = pd.Series(np.arange(len(g)), index=g.index)
    last_cross = idx.where(cross).ffill()
    xago = idx - last_cross
    m["xago"] = xago.where(xago < 10)
    # ---- 起漲點（打底完成 / 帶量突破）用的指標 ----
    m["dd60"] = (c / h.rolling(60).max() - 1) * 100                      # 距 60 日最高價
    m["up60"] = (c / l.rolling(60).min() - 1) * 100                      # 距 60 日最低價（低檔爆量用）
    m["hl"] = (l.rolling(5).min() / l.shift(5).rolling(20).min() - 1) * 100  # 近 5 日低點 vs 前 20 日低點（>0 = 底部墊高）
    m["a20"] = run_count(c > ma20)                                        # 連續站上 MA20 天數
    m["ma20s_prev"] = (ma20.shift(5) / ma20.shift(10) - 1) * 100         # 前一段 MA20 5 日變化
    m["dry"] = v.shift(1).rolling(5).mean() / vma20_prev                 # 前 5 日均量 / 前 20 日均量（<1 = 量縮）
    std = c.rolling(20).std()
    bbw = 4 * std / ma20 * 100                                            # 布林帶寬 %
    m["bbw"] = bbw
    m["sq"] = bbw / bbw.shift(10)                                         # 帶寬 vs 10 日前（<1 = 收斂）
    m["difup"] = run_count(dif > dif.shift(1))                            # DIF 連續上升天數
    m["brk"] = (c / c.shift(1).rolling(10).max() - 1) * 100              # 收盤 vs 前 10 日最高收盤（>0 = 突破）
    m["ma5up"] = (ma5 > ma5.shift(1)) & (c > ma5) & (c > ma10)
    # ---- 籌碼（張）----
    nan = pd.Series(np.nan, index=g.index)
    fo, it, de = (g[k] if k in g else nan for k in ("f", "t", "d"))
    mb, sb = (g[k] if k in g else nan for k in ("mb", "sb"))
    inst = fo.fillna(0) + it.fillna(0) + de.fillna(0)
    inst = inst.where(fo.notna() | it.notna() | de.notna())
    vol5 = v.rolling(5).sum()
    m["f5"] = fo.rolling(5, min_periods=3).sum()                      # 外資近 5 日買賣超
    m["t5"] = it.rolling(5, min_periods=3).sum()                      # 投信近 5 日買賣超
    m["i5"] = inst.rolling(5, min_periods=3).sum()                    # 三大法人近 5 日
    m["i5r"] = m["i5"] / vol5 * 100                                   # 佔近 5 日成交量 %
    m["i1"] = inst                                                    # 今日三大法人
    m["tdays"] = run_count(it > 0)                                    # 投信連買天數
    m["fdays"] = run_count(fo > 0)                                    # 外資連買天數
    m["mchg5"] = (mb / mb.shift(5) - 1) * 100                         # 融資餘額 5 日變化 %
    m["sbr"] = (sb / mb * 100).where(mb > 0)                          # 券資比 %
    m["f1"] = fo                                                      # 今日外資買賣超
    m["lim"] = limit_flag(c, h, l, prevC)                             # 1 漲停、-1 跌停
    # ---- 當沖候選用：流動性與多頭排列 ----
    m["val"] = c * v / 1e5                                                # 成交值（億元，收盤價 × 張數估算）
    m["align"] = (ma5 > ma20) & (ma20 > ma60) & (c > ma5)                 # 均線多頭排列且站上 MA5
    m["nh20"] = (c / h.rolling(20).max() - 1) * 100                       # 距 20 日最高價 %（0 = 創 20 日高）
    m["amp10"] = ((h - l) / prevC * 100).rolling(10).mean()               # 近 10 日平均振幅 %
    return m, dict(v=v, ma20=ma20, ma60=ma60, ma120=ma120, dif=dif, dea=dea, hist=hist, k=k, d=d)


COND_DAYS = 45  # 個股檔保留最近幾個交易日的條件數值


def evaluate(g):
    """回傳最後一天的各項指標數值；資料不足回傳 None。"""
    g = g.dropna(subset=["close", "high", "low"]).reset_index(drop=True)
    if len(g) < 130:
        return None
    m, x = metrics_frame(g)
    r = m.iloc[-1].to_dict()
    for key in ("a60", "shrink", "a20", "difup", "tdays", "fdays", "lim"):
        r[key] = int(r[key])
    r["xago"] = None if pd.isna(r["xago"]) else int(r["xago"])
    r["ma5up"] = bool(r["ma5up"])
    r["align"] = bool(r["align"])
    r["_series"] = series_json(g, x["v"], x["ma20"], x["ma60"], x["ma120"], x["dif"], x["dea"],
                               x["hist"], x["k"], x["d"])
    try:
        r["_series"]["sr"] = support_resistance(g, x)
    except Exception:
        pass
    r["_hist"] = m.tail(COND_DAYS).assign(date=g["date"])              # 模擬下單頁查「買進時條件」用
    if "f" in g and g["f"].notna().any():
        t = slice(max(0, len(g) - 120), len(g))
        for k, out in (("f", "fi"), ("t", "ti"), ("d", "di"), ("mb", "mb")):
            r["_series"][out] = [None if pd.isna(z) else round(float(z)) for z in g[k].iloc[t]]
    return r


def series_json(g, v, ma20, ma60, ma120, dif, dea, hist, k, d, n=120):
    """個股頁用：最近 n 天的 K 線與指標（欄位式陣列，節省空間）。"""
    t = slice(max(0, len(g) - n), len(g))
    rnd = lambda s, p=2: [None if (x is None or np.isnan(x)) else round(float(x), p) for x in s.iloc[t]]
    return {"t": [x.strftime("%Y-%m-%d") for x in g["date"].iloc[t]],
            "o": rnd(g["open"]), "h": rnd(g["high"]), "l": rnd(g["low"]), "c": rnd(g["close"]),
            "v": rnd(v, 0), "ma20": rnd(ma20), "ma60": rnd(ma60), "ma120": rnd(ma120),
            "dif": rnd(dif, 3), "dea": rnd(dea, 3), "osc": rnd(hist, 3), "k": rnd(k, 1), "d": rnd(d, 1)}


def tick_round(p):
    """依台股升降單位取整。"""
    t = 0.01 if p < 10 else 0.05 if p < 50 else 0.1 if p < 100 else 0.5 if p < 500 else 1 if p < 1000 else 5
    return round(round(p / t) * t, 2)


def support_resistance(g, x, n=120, k=5, vp_days=60, pick=3):
    """個股頁用：支撐與壓力價位。
    候選價位來自三種常見依據：
      1. 前波高低點：近 n 日的轉折高點/低點（左右各 k 天內最高/最低）
      2. 大量成交區：近 vp_days 日依成交量分布，成交最密集的價格帶（籌碼套牢/換手區）
      3. 均線：MA20、MA60、MA120 目前的位置
    價差在 max(1.5%, 0.5×ATR14) 以內的候選合併成一個價位，被越多依據、越多次碰到的價位越強。
    收盤以上的是壓力、以下的是支撐，各取離收盤最近的 pick 個（限 ±30% 內）。
    回傳 {"s": [[價位, 強度1~3, 依據], ...], "r": [...]}，由近到遠。"""
    g = g.tail(n).reset_index(drop=True)
    h, l, c = g["high"].to_numpy(float), g["low"].to_numpy(float), g["close"].to_numpy(float)
    v = x["v"].tail(n).to_numpy(float)
    dates = g["date"]
    last = c[-1]
    vm = np.nanmean(v) or 1.0
    prev_c = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - l, np.maximum(abs(h - prev_c), abs(l - prev_c)))
    atr = np.nanmean(tr[-14:])
    tol = max(last * 0.015, 0.5 * atr)
    cand = []  # (價位, 權重, 依據)
    m = len(g)
    for i in range(k, m - 2):
        lo_, hi_ = i - k, min(m, i + k + 1)
        vw = 1 + min(v[i] / vm, 3) * 0.3
        rec = 1 + 0.5 * i / m  # 越近的轉折點權重略高
        if h[i] == np.nanmax(h[lo_:hi_]):
            cand.append((h[i], vw * rec, f"前波高點 {dates.iloc[i]:%m/%d}"))
        if l[i] == np.nanmin(l[lo_:hi_]):
            cand.append((l[i], vw * rec, f"前波低點 {dates.iloc[i]:%m/%d}"))
    # 成交量分布（每天的量平均分到當天高低價之間）
    t = slice(max(0, m - vp_days), m)
    ph, pl, pv = h[t], l[t], v[t]
    lo_p, hi_p = np.nanmin(pl), np.nanmax(ph)
    if hi_p > lo_p:
        nb = 24
        edges = np.linspace(lo_p, hi_p, nb + 1)
        prof = np.zeros(nb)
        for a, b, vol in zip(pl, ph, pv):
            if np.isnan(vol):
                continue
            ia = min(nb - 1, int((a - lo_p) / (hi_p - lo_p) * nb))
            ib = min(nb - 1, int((b - lo_p) / (hi_p - lo_p) * nb))
            prof[ia:ib + 1] += vol / (ib - ia + 1)
        share = prof / prof.sum()
        for i in range(nb):
            left = share[i - 1] if i > 0 else 0
            right = share[i + 1] if i < nb - 1 else 0
            if share[i] >= left and share[i] >= right and share[i] >= 1.5 / nb:
                cand.append(((edges[i] + edges[i + 1]) / 2, 1 + share[i] * nb * 0.5, "大量成交區"))
    for key, name in (("ma20", "月線 MA20"), ("ma60", "季線 MA60"), ("ma120", "半年線 MA120")):
        val = x[key].iloc[-1]
        if not np.isnan(val):
            cand.append((float(val), 1.2, name))
    # 合併相近價位
    cand.sort(key=lambda z: z[0])
    groups = []
    for p, w, why in cand:
        if groups and p - groups[-1]["p"] <= tol:
            gr = groups[-1]
            gr["p"] = (gr["p"] * gr["w"] + p * w) / (gr["w"] + w)
            gr["w"] += w
            gr["why"].append(why)
        else:
            groups.append({"p": p, "w": w, "why": [why]})

    def fmt(gr):
        whys, seen = [], set()
        for y in gr["why"]:
            key = y.split(" ")[0] if y.startswith("前波") else y
            if key in seen and y.startswith("前波"):
                continue  # 同類轉折點只列一次日期，次數另外標示
            seen.add(key)
            whys.append(y)
        hits = {kk: sum(1 for y in gr["why"] if y.startswith(kk)) for kk in ("前波高點", "前波低點")}
        whys = [y + (f" 等 {hits[y[:4]]} 次" if y[:4] in hits and hits[y[:4]] > 1 else "") for y in whys]
        star = 3 if gr["w"] >= 4 else 2 if gr["w"] >= 2.2 else 1
        return [tick_round(gr["p"]), star, "、".join(whys)]

    sup = sorted([gr for gr in groups if gr["p"] < last and gr["p"] >= last * 0.7], key=lambda z: -z["p"])
    res = sorted([gr for gr in groups if gr["p"] > last and gr["p"] <= last * 1.3], key=lambda z: z["p"])
    out = {"s": [fmt(z) for z in sup[:pick]], "r": [fmt(z) for z in res[:pick]],
           "hi": tick_round(float(np.nanmax(h))), "lo": tick_round(float(np.nanmin(l))), "n": m}
    return out


# 條件定義（網頁上的勾選項目與這裡一致）
# 起漲點（打底完成）：長期下跌後量縮整理、底部墊高，今天以長紅站回 MA20
# 以 2374 佳能 2026-12-08 為範例歸納（當天外資連 2 日買超、融資減少），回測見 backtest.py。網頁上的「起漲點」預設與這裡一致。
BASE_RULES = {
    "成交量>500張": lambda r: r["vol"] > 500,
    "前段跌深(距60日高≥20%)": lambda r: r["dd60"] <= -20,
    "底部墊高": lambda r: r["hl"] > 0,
    "剛站回MA20(≤3天)": lambda r: 1 <= r["a20"] <= 3,
    "MA20下彎趨緩": lambda r: r["ma20s"] > r["ma20s_prev"],
    "先量縮(前5日≤0.8倍均量)": lambda r: r["dry"] <= 0.8,
    "MACD紅柱或DIF連升3天": lambda r: r["hist"] > 0 or r["difup"] >= 3,
    "長紅收高(漲≥2%,位置≥70%)": lambda r: r["chg"] >= 2 and r["pos"] >= 70,
    "今日三大法人買超": lambda r: r["i1"] > 0,
}


# 低檔爆量（波段名單用）：跌深、股價還在 60 日低點附近，今天爆出大量並收紅、收在當天上半部
LOWVOL_RULES = {
    "成交量>1000張": lambda r: r["vol"] > 1000,
    "成交值≥1億": lambda r: r["val"] >= 1,
    "前段跌深(距60日高≥20%)": lambda r: r["dd60"] <= -20,
    "低檔(距60日低≤15%)": lambda r: r["up60"] <= 15,
    "爆量(≥20日均量2.5倍)": lambda r: r["r20"] >= 2.5,
    "收紅且收在上半部": lambda r: r["chg"] > 0 and r["pos"] >= 50,
}
SWING_TYPES = {"打底完成": BASE_RULES, "低檔爆量": LOWVOL_RULES}


def swing_types(r):
    out = []
    for name, rules in SWING_TYPES.items():
        try:
            if all(f(r) for f in rules.values()):
                out.append(name)
        except (TypeError, KeyError):
            pass
    return out


# 外資逆勢：今天收跌停但外資買超／收漲停但外資賣超（網頁「策略」選單裡也有）
CONTRA_RULES = {
    "外資買跌停": lambda r: r["lim"] == -1 and not pd.isna(r["f1"]) and r["f1"] > 0,
    "外資賣漲停": lambda r: r["lim"] == 1 and not pd.isna(r["f1"]) and r["f1"] < 0,
}


# 當沖候選：昨天有量（流動性夠）＋均線多頭的強勢股，給隔天當沖挑標的。網頁「策略」選單的「當沖候選」與這裡一致。
DT_RULES = {
    "成交量≥3000張": lambda r: r["vol"] >= 3000,
    "成交值≥3億": lambda r: r["val"] >= 3,
    "量≥20日均量1.2倍": lambda r: r["r20"] >= 1.2,
    "均線多頭排列": lambda r: bool(r["align"]),
    "MA20向上": lambda r: r["ma20s"] >= 0,
    "距20日高≤8%": lambda r: r["nh20"] >= -8,
}


def is_dt(r):
    try:
        return all(f(r) for f in DT_RULES.values())
    except (TypeError, KeyError):
        return False


def write_daytrade_json(dts, trade_date, n=15):
    """盤前分析用：當沖候選（依成交值排序前 n 檔）→ data/premarket/daytrade.json"""
    def num(x, p=2):
        return None if x is None or pd.isna(x) else round(float(x), p)
    rows = []
    for r in dts[:n]:
        s = r.get("_series") or {}
        c, h, l, o = (s.get(k) or [None] for k in ("c", "h", "l", "o"))
        cc = [x for x in c if x is not None]
        sr = s.get("sr") or {}
        rows.append({
            "code": r["code"], "name": r["name"], "market": r["market"],
            "close": num(r["close"]), "chg_pct": num(r["chg"]), "open": o[-1], "high": h[-1], "low": l[-1],
            "vol_lots": int(r["vol"]), "value_yi": num(r["val"], 1), "vol_vs_20d": num(r["r20"]),
            "ma5": num(sum(cc[-5:]) / 5) if len(cc) >= 5 else None,
            "from_20d_high_pct": num(r["nh20"]), "amp10_pct": num(r.get("amp10")),
            "limit_up": int(r["lim"]) == 1, "foreign_lots": num(r.get("f1"), 0), "insti_lots": num(r.get("i1"), 0),
            "foreign_5d_lots": num(r.get("f5"), 0),
            "support": [x[0] for x in sr.get("s", [])][:2], "resistance": [x[0] for x in sr.get("r", [])][:2],
        })
    out = {"date": f"{trade_date:%Y-%m-%d}", "rule": "量>3000張、成交值≥3億、量≥20日均量1.2倍、MA5>MA20>MA60且收在MA5上、MA20向上、距20日高≤8%",
           "count": len(dts), "rows": rows}
    d = os.path.join(DATA_DIR, "premarket")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "daytrade.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"  當沖候選 {len(dts)} 檔 → data/premarket/daytrade.json")


def _swing_row(r, num):
    """波段名單／追蹤股的一列：最近 3 天 K 線、均線、法人、支撐壓力（各 3 個，[價位, 強度1~3, 依據]）"""
    s = r.get("_series") or {}
    k3 = [{"date": t, "open": o, "high": h, "low": l, "close": c}
          for t, o, h, l, c in list(zip(*(s.get(x) or [] for x in ("t", "o", "h", "l", "c"))))[-3:]]
    lows = [x for x in (s.get("l") or [])[-10:] if x is not None]
    sr = s.get("sr") or {}
    ma = lambda key: (s.get(key) or [None])[-1]
    return {"code": r["code"], "name": r["name"], "market": r["market"],
            "close": num(r["close"]), "chg_pct": num(r["chg"]), "k3": k3,
            "vol_lots": int(r["vol"]), "value_yi": num(r["val"], 1), "vol_vs_20d": num(r["r20"]),
            "ma20": ma("ma20"), "ma60": ma("ma60"), "low10": min(lows) if lows else None,
            "from_60d_high_pct": num(r.get("dd60")), "from_60d_low_pct": num(r.get("up60")),
            "foreign_lots": num(r.get("f1"), 0), "insti_lots": num(r.get("i1"), 0),
            "foreign_5d_lots": num(r.get("f5"), 0), "trust_5d_lots": num(r.get("t5"), 0),
            "support": sr.get("s", []), "resistance": sr.get("r", [])}


def write_swing_json(results, trade_date, n=20):
    """盤前分析用：波段名單（打底完成 或 低檔爆量）＋追蹤中股票的最新狀態 → data/premarket/swing.json
    追蹤清單（環境變數 SWING_WATCH 或 data/premarket/swing_watch.json）由排程從 premarket-ai 分支下載（沒有就略過）"""
    def num(x, p=2):
        return None if x is None or pd.isna(x) else round(float(x), p)
    hits = []
    for r in results:
        t = swing_types(r)
        if t:
            hits.append((r, t))
    hits.sort(key=lambda z: -z[0]["val"])
    rows = [dict(_swing_row(r, num), types=t) for r, t in hits[:n]]
    watch, wpath = [], os.environ.get("SWING_WATCH") or os.path.join(DATA_DIR, "premarket", "swing_watch.json")
    if os.path.exists(wpath):
        try:
            with open(wpath, encoding="utf-8") as f:
                wl = json.load(f).get("rows") or []
            by = {r["code"]: r for r in results}
            for w in wl:
                r = by.get(str(w.get("code")))
                watch.append(dict(_swing_row(r, num), types=swing_types(r)) if r else {"code": w.get("code"), "missing": True})
        except Exception as e:  # noqa
            print("  追蹤清單讀取失敗：", e)
    out = {"date": f"{trade_date:%Y-%m-%d}",
           "rules": {k: list(v) for k, v in SWING_TYPES.items()},
           "count": len(hits), "rows": rows, "watch": watch}
    d = os.path.join(DATA_DIR, "premarket")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "swing.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"  波段名單 {len(hits)} 檔、追蹤 {len(watch)} 檔 → data/premarket/swing.json")


def check_base(r):
    out = {}
    for k, f in BASE_RULES.items():
        try:
            out[k] = bool(f(r))
        except (TypeError, KeyError):
            out[k] = False
    return out


def check(r, a):
    big_ok = r.get("big") is not None and r["big"] >= a.big_min
    if a.big_mode == "increase" and r.get("bigprev") is not None:
        big_ok = big_ok and r["big"] > r["bigprev"]
    return {
        "大戶持股": big_ok,
        "成交量": r["vol"] > a.min_vol,
        "昨日量倍率": r["ry"] >= a.vol_ratio_y,
        "20日均量倍率": r["r20"] >= a.vol_ratio_20,
        "K棒收盤位置": r["pos"] >= a.close_pos,
        "MA20走平或向上": r["ma20s"] >= -a.ma20_flat_tol,
        "MA60剛站回": 1 <= r["a60"] <= a.ma60_window,
        "MA120支撐": 0 <= r["d120"] <= a.ma120_dist,
        "MACD": r["hist"] > 0 or r["shrink"] >= a.macd_shrink_days,
        "KD黃金交叉": r["K"] > r["D"] and r["xago"] is not None and r["xago"] < a.kd_window,
    }


# ----------------------------------------------------------------------------
# 大戶持股（TDCC）
# ----------------------------------------------------------------------------
BIG_LEVELS = (12, 13, 14, 15)  # 12: 400,001-600,000股 ... 15: 1,000,001股以上 → 400張以上


def tdcc_latest():
    """下載最新一週全市場股權分散表，存成快照。回傳 (資料日期, {code: 大戶比例%})"""
    r = http_get("https://opendata.tdcc.com.tw/getOD.ashx", {"id": "1-5"})
    txt = r.content.decode("utf-8-sig", errors="ignore")
    df = pd.read_csv(io.StringIO(txt), dtype=str)
    df.columns = [c.strip() for c in df.columns]
    date_col, code_col, lvl_col = df.columns[0], df.columns[1], df.columns[2]
    pct_col = df.columns[-1]
    date = str(df[date_col].iloc[0]).strip()
    path = os.path.join(TDCC_DIR, f"tdcc_{date}.csv")
    if not os.path.exists(path):
        df.to_csv(path, index=False, encoding="utf-8-sig")
    return date, tdcc_ratio_from_df(df, code_col, lvl_col, pct_col)


def tdcc_ratio_from_df(df, code_col, lvl_col, pct_col):
    df = df.copy()
    df["lvl"] = pd.to_numeric(df[lvl_col], errors="coerce")
    df["pct"] = pd.to_numeric(df[pct_col], errors="coerce")
    df["code"] = df[code_col].astype(str).str.strip()
    big = df[df["lvl"].isin(BIG_LEVELS)].groupby("code")["pct"].sum()
    return big.to_dict()


def tdcc_cached_snapshots():
    snaps = {}
    for f in sorted(os.listdir(TDCC_DIR)):
        m = re.match(r"tdcc_(\d{8})\.csv$", f)
        if m:
            df = pd.read_csv(os.path.join(TDCC_DIR, f), dtype=str)
            c = df.columns
            snaps[m.group(1)] = tdcc_ratio_from_df(df, c[1], c[2], c[-1])
    return snaps


def tdcc_query_stock(code, date_str):
    """從 TDCC 查詢網頁查單一股票、指定週的大戶(400張以上)比例。失敗回傳 None。"""
    url = "https://www.tdcc.com.tw/portal/zh/smWeb/qryStock"
    try:
        page = SESSION.get(url, timeout=30).text
        tok = re.search(r'name="SYNCHRONIZER_TOKEN"\s+value="([^"]+)"', page) or \
            re.search(r'value="([^"]+)"\s+name="SYNCHRONIZER_TOKEN"', page)
        dates = re.findall(r'<option[^>]*value="(\d{8})"', page)
        if not tok or not dates:
            return None
        if date_str not in dates:
            return None
        data = {"SYNCHRONIZER_TOKEN": tok.group(1), "SYNCHRONIZER_URI": "/portal/zh/smWeb/qryStock",
                "method": "submit", "firDate": dates[0], "scaDate": date_str,
                "sqlMethod": "StockNo", "stockNo": code, "stockName": ""}
        html = SESSION.post(url, data=data, timeout=30).text
        rows = re.findall(r"<tr>\s*<td[^>]*>\s*(\d+)\s*</td>(.*?)</tr>", html, re.S)
        total = 0.0
        found = False
        for lvl, rest in rows:
            if int(lvl) in BIG_LEVELS:
                cells = re.findall(r"<td[^>]*>(.*?)</td>", rest, re.S)
                if cells:
                    total += to_num(re.sub("<[^>]+>", "", cells[-1]))
                    found = True
        time.sleep(1.0)
        return total if found else None
    except Exception:
        return None


def tdcc_available_dates():
    try:
        page = SESSION.get("https://www.tdcc.com.tw/portal/zh/smWeb/qryStock", timeout=30).text
        return re.findall(r'<option[^>]*value="(\d{8})"', page)
    except Exception:
        return []


# ----------------------------------------------------------------------------
# 主程式
# ----------------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description="台股條件選股")
    p.add_argument("--date", help="篩選日期 YYYYMMDD（預設：最近一個有資料的交易日）")
    p.add_argument("--days", type=int, default=180, help="下載的交易日數（MA120+MACD 需要至少 150）")
    p.add_argument("--sleep", type=float, default=3.0, help="每次下載間隔秒數（太快會被交易所暫時封鎖）")
    p.add_argument("--min-vol", type=float, default=1000, help="當日成交量 > N 張")
    p.add_argument("--vol-ratio-y", type=float, default=2.0, help="今量/昨量 ≥ N 倍")
    p.add_argument("--vol-ratio-20", type=float, default=1.5, help="今量/前20日均量 ≥ N 倍")
    p.add_argument("--close-pos", type=float, default=60, help="K棒收盤位置 ≥ N%%")
    p.add_argument("--ma20-flat-tol", type=float, default=0.3, help="MA20 比 5 日前下滑不超過 N%% 視為走平")
    p.add_argument("--ma60-window", type=int, default=3, help="MA60 剛站回：站上 MA60 不超過 N 天")
    p.add_argument("--ma120-dist", type=float, default=10.0, help="MA120 支撐：收盤在 MA120 之上 N%% 以內")
    p.add_argument("--macd-shrink-days", type=int, default=2, help="綠柱收斂：連續 N 日縮短")
    p.add_argument("--kd-window", type=int, default=3, help="KD 黃金交叉：近 N 日內發生")
    p.add_argument("--big-mode", choices=["increase", "none"], default="increase",
                   help="大戶條件：increase=400張以上大戶持股比例較上週增加；none=只看比例門檻")
    p.add_argument("--big-min", type=float, default=0.0, help="400張以上大戶持股比例至少 N%%")
    p.add_argument("--skip-big", action="store_true", help="完全不查大戶資料")
    p.add_argument("--no-open", action="store_true", help="跑完不要自動開啟網頁")
    p.add_argument("--news-limit", type=int, default=300,
                   help="GitHub 模式：整理新聞的股票數（策略命中股＋成交量前幾名），0 = 不抓")
    p.add_argument("--site", action="store_true",
                   help="GitHub 模式：網頁另存為 docs/index.html，並刪除用不到的舊日K快取")
    a = p.parse_args()

    global SLEEP
    SLEEP = a.sleep

    end = dt.datetime.strptime(a.date, "%Y%m%d").date() if a.date else dt.date.today()
    hist = build_history(end, a.days)
    hist = hist[hist["code"].astype(str).str.match(r"^[1-9]\d{3}$")]  # 只留一般股票（排除 ETF/權證）
    last_date = hist["date"].max()
    tag = f"{last_date:%Y%m%d}"
    print(f"\n篩選基準日：{last_date:%Y-%m-%d}，股票數：{hist[hist['date'] == last_date]['code'].nunique()}")

    hist = hist.sort_values(["code", "date"])
    names = hist[hist["date"] == last_date].drop_duplicates("code").set_index("code")[["name", "market"]]
    results = []
    print("計算技術指標...")
    for code, g in hist.groupby("code"):
        if code not in names.index or g["date"].iloc[-1] != last_date:
            continue  # 今天沒交易（停牌）
        r = evaluate(g)
        if r is None:
            continue
        r["code"], r["name"], r["market"] = code, names.loc[code, "name"], names.loc[code, "market"]
        results.append(r)

    # 大戶持股（全市場本週比例；上週比例來自本機快照，沒有快照時逐檔查詢量能條件通過的股票）
    this_date = prev_date = None
    if not a.skip_big:
        print("下載集保大戶（400張以上）持股資料...")
        this_map, prev_map = {}, {}
        try:
            this_date, this_map = tdcc_latest()
        except Exception as e:
            print("  TDCC opendata 下載失敗：", e)
        snaps = tdcc_cached_snapshots()
        older = sorted(d for d in snaps if this_date and d < this_date)
        if older:
            prev_date = older[-1]
            prev_map = snaps[prev_date]
        elif this_date:
            avail = [d for d in tdcc_available_dates() if d < this_date]
            if avail:
                prev_date = max(avail)
                qpath = os.path.join(TDCC_DIR, f"query_{prev_date}.json")
                cache = json.load(open(qpath, encoding="utf-8")) if os.path.exists(qpath) else {}
                todo = [r["code"] for r in results
                        if r["vol"] > a.min_vol and r["ry"] >= a.vol_ratio_y and r["code"] not in cache]
                if todo:
                    print(f"  本機還沒有上週快照，逐檔查詢 {prev_date} 的資料（{len(todo)} 檔，量能條件通過者）...")
                for c in todo:
                    cache[c] = tdcc_query_stock(c, prev_date)
                json.dump(cache, open(qpath, "w", encoding="utf-8"))
                prev_map = {k: v for k, v in cache.items() if v is not None}
        for r in results:
            r["big"] = this_map.get(r["code"])
            r["bigprev"] = prev_map.get(r["code"])
        print(f"  集保資料週：本週 {this_date}，上週 {prev_date}（有上週資料 {len(prev_map)} 檔）")
    else:
        a.big_mode = "none"
        for r in results:
            r["big"] = r["bigprev"] = None

    # 用預設條件篩一次（主控台輸出 + CSV）
    names_c = list(check(results[0], a).keys())
    if a.skip_big:
        names_c.remove("大戶持股")
    print("\n各條件通過檔數（單一條件 / 依序累計）：")
    alive = results
    for cn in names_c:
        single = sum(check(r, a)[cn] for r in results)
        alive = [r for r in alive if check(r, a)[cn]]
        print(f"  {cn:<12s} 單獨 {single:>5d} 檔 ｜ 累計剩 {len(alive):>4d} 檔")

    cols = {"code": "代號", "name": "名稱", "market": "市場", "close": "收盤", "chg": "漲跌%",
            "vol": "成交量(張)", "ry": "昨量倍率", "r20": "20日均量倍率", "pos": "收盤位置%",
            "ma20s": "MA20 5日變化%", "a60": "站上MA60天數", "d120": "距MA120%", "hist": "MACD柱",
            "shrink": "綠柱縮短天數", "K": "K", "D": "D", "xago": "KD交叉幾天前",
            "big": "大戶比例%", "bigprev": "大戶上週%"}
    all_df = pd.DataFrame(results)[list(cols)].rename(columns=cols)
    all_df.to_csv(os.path.join(OUT_DIR, f"all_{tag}.csv"), index=False, encoding="utf-8-sig")
    out = all_df[all_df["代號"].isin([r["code"] for r in alive])]
    print("\n" + "=" * 70)
    if out.empty:
        print(f"{tag} 沒有股票同時符合全部條件。（可在網頁上取消勾選或放寬條件）")
    else:
        with pd.option_context("display.max_rows", 200, "display.width", 250,
                               "display.unicode.east_asian_width", True,
                               "display.float_format", "{:,.2f}".format):
            print(f"{tag} 符合全部條件的股票（{len(out)} 檔）：")
            print(out.to_string(index=False))
        out.to_csv(os.path.join(OUT_DIR, f"result_{tag}.csv"), index=False, encoding="utf-8-sig")

    base = [r for r in results if all(check_base(r).values())]
    print(f"\n【起漲點（打底完成）】{len(base)} 檔：" +
          ("、".join(f"{r['code']} {r['name']}" for r in base) if base else "無"))
    dts = sorted((r for r in results if is_dt(r)), key=lambda r: -r["val"])
    print(f"【當沖候選（有量＋趨勢）】{len(dts)} 檔：" +
          ("、".join(f"{r['code']} {r['name']}（{r['val']:.1f}億）" for r in dts) if dts else "無"))
    try:
        write_daytrade_json(dts, last_date)
    except Exception as e:  # noqa
        print("  當沖候選 JSON 輸出失敗：", e)
    try:
        write_swing_json(results, last_date)
    except Exception as e:  # noqa
        print("  波段名單 JSON 輸出失敗：", e)
    for label, fn in CONTRA_RULES.items():
        hit = [r for r in results if fn(r)]
        print(f"【{label}】{len(hit)} 檔：" + ("、".join(f"{r['code']} {r['name']}" for r in hit) if hit else "無"))
    html_path = write_html(tag, results, a, this_date, prev_date)
    if a.site:
        site_dir = os.path.join(BASE_DIR, "docs")
        os.makedirs(site_dir, exist_ok=True)
        import shutil
        shutil.copy(html_path, os.path.join(site_dir, "index.html"))
        write_stock_files(results, os.path.join(site_dir, "stocks"))
        if a.news_limit > 0:
            write_news(results, a, os.path.join(site_dir, "news"))
        # 模擬下單頁用：全市場最新收盤價（含停牌/資料不足的股票）
        # 當天沒成交（收盤價空白）的股票改用最近一個有成交日的收盤價，看盤頁才知道它的市場別
        last = (hist[hist["date"] > last_date - pd.Timedelta(days=60)].dropna(subset=["close"])
                .sort_values("date").drop_duplicates("code", keep="last"))
        prices = {"date": f"{last_date:%Y-%m-%d}",
                  "rows": [[r.code, r.name, 0 if r.market == "上市" else 1, r2(r.close)]
                           for r in last.itertuples()]}
        with open(os.path.join(site_dir, "prices.json"), "w", encoding="utf-8") as f:
            json.dump(prices, f, ensure_ascii=False, separators=(",", ":"))
        # 看盤頁「當沖」清單：今天收盤後的當沖候選（隔天盤中用），依成交值排序
        # 欄位：代號、名稱、成交值(億)、是否漲停(1/-1/0)、量／20日均量、近10日平均振幅%
        daytrade = {"date": f"{last_date:%Y-%m-%d}",
                    "rows": [[r["code"], r["name"], r2(r["val"]), int(r["lim"]), r2(r["r20"]), r2(r["amp10"], 1)]
                             for r in dts]}
        with open(os.path.join(site_dir, "daytrade.json"), "w", encoding="utf-8") as f:
            json.dump(daytrade, f, ensure_ascii=False, separators=(",", ":"))
        # 大盤指數（加權、櫃買、台指期近月）每日收盤與量 → docs/market.json
        from market_index import write_market_json
        write_market_json(site_dir, DATA_DIR, http_get, SESSION, last_date.date())
        # 強勢股波段：大盤燈號（每日）與名單（每週）→ docs/strong.json（即時看盤頁用）；要在大盤指數更新之後
        try:
            from strong import update_strong
            shutil.copy(update_strong(hist, DATA_DIR), os.path.join(site_dir, "strong.json"))
        except Exception as e:  # noqa
            print("  強勢股波段輸出失敗：", e)
        # 自動模擬買進：先處理今天的買單與持股，再排隔天的買單 → docs/autosim.json
        try:
            from autosim import update_autosim
            shutil.copy(update_autosim(hist, DATA_DIR), os.path.join(site_dir, "autosim.json"))
        except Exception as e:  # noqa
            print("  自動模擬更新失敗：", e)
            if os.path.exists(os.path.join(DATA_DIR, "autosim.json")):
                shutil.copy(os.path.join(DATA_DIR, "autosim.json"), site_dir)
        # 贏 0050 比較（純抱 0050、70/30、強勢 10 檔）→ docs/beat0050.json；要在 strong.json、autosim.json 更新之後
        try:
            from beat0050 import update_beat
            shutil.copy(update_beat(hist, DATA_DIR), os.path.join(site_dir, "beat0050.json"))
        except Exception as e:  # noqa
            print("  贏0050比較更新失敗：", e)
            if os.path.exists(os.path.join(DATA_DIR, "beat0050.json")):
                shutil.copy(os.path.join(DATA_DIR, "beat0050.json"), site_dir)
        shutil.copy(os.path.join(DATA_DIR, "autosim_replay.json"), site_dir)
        for f in ("autosim.html", "trade.html", "live.html", "mtf.js", "conds.js", "sync.js", "firebase-config.js"):
            shutil.copy(os.path.join(BASE_DIR, f), os.path.join(site_dir, f))
        oldest = hist["date"].min()
        for folder in (DAILY_DIR, CHIPS_DIR):
            for f in os.listdir(folder):
                m = re.match(r"(twse|tpex)_(\d{8})\.csv$", f)
                if m and pd.Timestamp(m.group(2)) < oldest:
                    os.remove(os.path.join(folder, f))
        a.no_open = True
    print(f"\n互動網頁：{html_path}")
    print(f"全部股票指標：{os.path.join(OUT_DIR, f'all_{tag}.csv')}")
    if not a.no_open:
        import webbrowser
        webbrowser.open("file:///" + html_path.replace("\\", "/"))


# ----------------------------------------------------------------------------
# 個股新聞（Google 新聞 RSS）
# ----------------------------------------------------------------------------
def fetch_news(code, name, n=12, days=30):
    import email.utils
    import xml.etree.ElementTree as ET
    q = f'"{name}" {code}'
    r = SESSION.get("https://news.google.com/rss/search",
                    params={"q": q + f" when:{days}d", "hl": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant"},
                    timeout=20)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        src = (it.findtext("source") or "").strip()
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        try:
            d = email.utils.parsedate_to_datetime(it.findtext("pubDate") or "")
            d = d.astimezone(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
        except Exception:
            d = ""
        link = (it.findtext("link") or "").strip()
        if title and link.startswith("http"):
            out.append({"t": title, "u": link, "s": src, "d": d})
    out.sort(key=lambda x: x["d"], reverse=True)
    return out[:n]


def fetch_news_cnyes(name, n=12, days=30):
    """鉅亨網關鍵字新聞（API 回應快、較不會限流）。"""
    r = SESSION.get("https://ess.api.cnyes.com/ess/api/v1/news/keyword",
                    params={"q": name, "limit": 20, "page": 1}, timeout=20)
    r.raise_for_status()
    items = ((r.json().get("data") or {}).get("items")) or []
    tz = dt.timezone(dt.timedelta(hours=8))
    cutoff = dt.datetime.now(tz) - dt.timedelta(days=days)
    out = []
    for it in items:
        try:
            t = dt.datetime.fromtimestamp(int(it["publishAt"]), tz)
        except Exception:
            continue
        if t < cutoff or not it.get("newsId"):
            continue
        title = re.sub(r"</?mark>", "", str(it.get("title") or "")).strip()
        if title:
            out.append({"t": title, "u": f"https://news.cnyes.com/news/id/{int(it['newsId'])}",
                        "s": "鉅亨網", "d": t.strftime("%Y-%m-%d %H:%M")})
    return out[:n]


def write_news(results, a, folder):
    """鉅亨網：策略命中股＋成交量前幾名（共 news_limit 檔）；Google 新聞：策略命中股（會限流，所以放慢）。"""
    os.makedirs(folder, exist_ok=True)
    hits = [r for r in results if all(check_base(r).values()) or is_dt(r)
            or any(fn(r) for fn in CONTRA_RULES.values())
            or sum(not v for v in check(r, a).values()) <= 1]
    hit_ids = {r["code"] for r in hits}
    rest = sorted((r for r in results if r["code"] not in hit_ids), key=lambda r: -r["vol"])
    todo = (hits + rest)[: a.news_limit]
    print(f"下載個股新聞（鉅亨網 {len(todo)} 檔，Google 新聞 {min(len(hits), 60)} 檔）...")
    stats = {"cnyes": 0, "google": 0, "fail": 0}
    google_ok = True
    for i, r in enumerate(todo):
        items = []
        try:
            items += fetch_news_cnyes(r["name"])
            stats["cnyes"] += 1
        except Exception:  # noqa
            stats["fail"] += 1
        if google_ok and r["code"] in hit_ids and i < 60:
            for attempt in range(2):
                try:
                    items += fetch_news(r["code"], r["name"])
                    stats["google"] += 1
                    break
                except Exception as e:  # noqa
                    if "429" in str(e) and attempt == 0:
                        time.sleep(30)
                        continue
                    if "429" in str(e):
                        google_ok = False  # 被限流就停用 Google，只用鉅亨網
                    break
            time.sleep(4)
        seen, merged = set(), []
        for it in sorted(items, key=lambda x: x["d"], reverse=True):
            key = re.sub(r"\W", "", it["t"])[:30]
            if key not in seen:
                seen.add(key)
                merged.append(it)
        with open(os.path.join(folder, f"{r['code']}.json"), "w", encoding="utf-8") as f:
            json.dump({"at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "items": merged[:15]}, f,
                      ensure_ascii=False, separators=(",", ":"))
        time.sleep(0.8)
    print(f"  新聞完成：鉅亨網 {stats['cnyes']} 檔、Google {stats['google']} 檔、失敗 {stats['fail']} 檔")


def big_asof(snaps, code, date):
    """某一天看得到的大戶比例（本週、上週）。集保資料日當天還沒公布，所以只用更早的；沒有就是 None。"""
    ds = sorted(d for d in snaps if d < date)
    if not ds or (pd.Timestamp(date) - pd.Timestamp(ds[-1])).days > 12:
        return None, None
    return snaps[ds[-1]].get(code), snaps[ds[-2]].get(code) if len(ds) > 1 else None


def cond_history(r, snaps):
    """最近 COND_DAYS 天每天收盤的條件數值：{"t": 日期, "r": cond_values 陣列}。"""
    t, rows = [], []
    for d in r["_hist"].to_dict("records"):
        d["big"], d["bigprev"] = big_asof(snaps, r["code"], f"{d['date']:%Y%m%d}")
        t.append(f"{d['date']:%Y-%m-%d}")
        rows.append(cond_values(d))
    return {"t": t, "r": rows}


def write_stock_files(results, folder):
    os.makedirs(folder, exist_ok=True)
    snaps = tdcc_cached_snapshots()
    for f in os.listdir(TDCC_DIR):   # 還沒有全市場快照的那週：用當時逐檔查詢的結果
        q = re.match(r"query_(\d{8})\.json$", f)
        if q and q.group(1) not in snaps:
            with open(os.path.join(TDCC_DIR, f), encoding="utf-8") as fh:
                snaps[q.group(1)] = {k: v for k, v in json.load(fh).items() if v is not None}
    for r in results:
        r["_series"]["cd"] = cond_history(r, snaps)
        with open(os.path.join(folder, f"{r['code']}.json"), "w", encoding="utf-8") as f:
            json.dump(r["_series"], f, ensure_ascii=False, separators=(",", ":"))


def r2(x, n=2):
    if x is None or (isinstance(x, float) and (np.isnan(x) or np.isinf(x))):
        return None
    return round(float(x), n)


def cond_values(r):
    """一檔股票某一天的條件數值（收盤之後的欄位），順序對應 conds.js 的 C（從 close 開始）。"""
    return [r2(r["close"]), r2(r["chg"]),
            int(round(r["vol"])), r2(r["ry"]), r2(r["r20"]), r2(r["pos"], 1), r2(r["ma20s"]),
            int(r["a60"]), r2(r["d120"]), r2(r["hist"], 3), int(r["shrink"]), r2(r["K"], 1),
            r2(r["D"], 1), None if pd.isna(r["xago"]) else int(r["xago"]), r2(r.get("big")), r2(r.get("bigprev")),
            r2(r["dd60"]), r2(r["hl"]), int(r["a20"]), r2(r["ma20s_prev"]), r2(r["dry"]), r2(r["sq"]),
            int(r["difup"]), r2(r["brk"]),
            r2(r["f5"], 0), r2(r["t5"], 0), r2(r["i5"], 0), r2(r["i5r"]), r2(r["i1"], 0),
            int(r["tdays"]), int(r["fdays"]), r2(r["mchg5"]), r2(r["sbr"]),
            r2(r["f1"], 0), int(r["lim"]),
            r2(r["val"]), int(r["align"]), r2(r["nh20"]), r2(r["amp10"], 1), r2(r["up60"])]


def build_data_json(tag, results, a, this_date, prev_date):
    rows = [[r["code"], r["name"], 0 if r["market"] == "上市" else 1] + cond_values(r) for r in results]
    cfg = {"date": f"{tag[:4]}-{tag[4:6]}-{tag[6:]}", "tdcc": this_date, "tdccPrev": prev_date,
           "def": {"minVol": a.min_vol, "ry": a.vol_ratio_y, "r20": a.vol_ratio_20, "pos": a.close_pos,
                   "ma20": a.ma20_flat_tol, "ma60": a.ma60_window, "ma120": a.ma120_dist,
                   "macd": a.macd_shrink_days, "kd": a.kd_window, "bigMin": a.big_min,
                   "bigInc": a.big_mode == "increase"}}
    return {"cfg": cfg, "rows": rows}


def write_html(tag, results, a, this_date, prev_date):
    data = build_data_json(tag, results, a, this_date, prev_date)
    js = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    with open(os.path.join(OUT_DIR, f"data_{tag}.json"), "w", encoding="utf-8") as f:
        f.write(js)
    tpl = open(os.path.join(BASE_DIR, "report_template.html"), encoding="utf-8").read()
    conds = open(os.path.join(BASE_DIR, "conds.js"), encoding="utf-8").read()
    html = tpl.replace("/*__CONDS__*/", conds).replace("/*__DATA__*/null", js)
    path = os.path.join(OUT_DIR, f"report_{tag}.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    return path


SLEEP = 3.0

if __name__ == "__main__":
    main()
