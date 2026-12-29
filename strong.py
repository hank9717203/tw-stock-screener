#!/usr/bin/env python3
"""強勢股名單（每週）與「能不能開新單」燈號（每日）。

規則（回測見專案討論串「精進選股與進出場策略」）：
- 燈號：加權指數收盤在 60 日均線之上才開新單
- 強度分數：在「近 20 日平均成交值 1 億以上」的股票裡，
  離一年高點的距離、近 120 日漲幅（除以波動）兩項排名百分位的平均，0～100
- 名單：分數由高到低，排除近 5 日漲幅前 30%、以及成交值相對 20 日平均放大前 30% 的股票
- 每週用當週最後一個交易日的收盤算一次；持股分數低於 60 視為轉弱

一年高點要 250 個交易日，而且要還原除權息，data/daily 不夠長，所以改抓 Yahoo 財經日K。
"""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import requests

YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/"
MIN_VAL = 1.0      # 近 20 日平均成交值（億）
LIST_N = 10
SELL_SCORE = 60


def week_end(dates):
    """最近一個已結束的交易週的最後一個交易日。"""
    dates = sorted(pd.Timestamp(d) for d in set(dates))
    last = dates[-1]
    if last.weekday() >= 4:
        return last
    monday = last - pd.Timedelta(days=last.weekday())
    before = [d for d in dates if d < monday]
    return before[-1] if before else None


def fetch_yahoo(ticker, retries=3):
    for k in range(retries):
        try:
            r = requests.get(YAHOO + ticker, params={"interval": "1d", "range": "2y"},
                             headers={"User-Agent": "Mozilla/5.0"}, timeout=25)
            r.raise_for_status()
            x = r.json()["chart"]["result"][0]
            q = x["indicators"]["quote"][0]
            d = pd.DataFrame({c: q[c] for c in ("open", "high", "low", "close", "volume")}, dtype=float)
            d["adj"] = np.array(x["indicators"]["adjclose"][0]["adjclose"], dtype=float)
            d.index = (pd.to_datetime(x["timestamp"], unit="s") + pd.Timedelta(hours=8)).normalize()
            d = d.dropna(subset=["open", "close"])
            return d[(d["close"] > 0) & (d["volume"] > 0) & ~d.index.duplicated(keep="last")]
        except Exception:  # noqa
            time.sleep(2 * k + 1)
    return None


def score_frame(frames, day):
    """frames: {代號: 日K}。回傳 day 當天的分數表（index=代號）。計算方式與回測相同。"""
    day = pd.Timestamp(day)
    cal = pd.DatetimeIndex(sorted(set().union(*(d.index for d in frames.values()))))
    cal = cal[cal <= day]
    wide = lambda f: pd.DataFrame({c: f(d) for c, d in frames.items()}).reindex(cal)  # noqa: E731
    C = wide(lambda d: d["adj"])
    H = wide(lambda d: d["high"] * d["adj"] / d["close"])
    V = wide(lambda d: d["close"] * d["volume"] / 1e8)
    R = C / C.shift() - 1
    R = R.where(R.abs() <= 0.115, 0)          # 超過漲跌停＝減資等沒還原的跳動，當作沒漲跌
    P = (1 + R.fillna(0)).cumprod().where(C.notna())
    H = H * P / C
    va = V.rolling(20, min_periods=15).mean()
    vol = R.rolling(60, min_periods=40).std()
    t = pd.DataFrame({
        "close": pd.Series({c: d["close"].get(day, np.nan) for c, d in frames.items()}),
        "va": va.iloc[-1], "v": V.iloc[-1],
        "hi": P.iloc[-1] / H.rolling(250, min_periods=120).max().iloc[-1] - 1,
        "m120": P.iloc[-1] / P.shift(120).iloc[-1] - 1,
        "m5": P.iloc[-1] / P.shift(5).iloc[-1] - 1,
        "volr": V.iloc[-1] / va.shift().iloc[-1],
        "old": P.shift(130).iloc[-1], "sd": vol.iloc[-1]})
    t = t[(t["va"] >= MIN_VAL) & t["close"].notna() & t["old"].notna() & (t["v"] > 0.3)].copy()
    rk = lambda s: s.rank(pct=True)  # noqa: E731
    t["score"] = (rk(t["hi"]) + rk(t["m120"] / t["sd"])) / 2 * 100
    t["calm"] = (rk(t["m5"]) < 0.7) & (rk(t["volr"]) < 0.7)
    return t.sort_values("score", ascending=False)


def market_light(data_dir):
    x = pd.read_csv(os.path.join(data_dir, "index", "twse.csv"), encoding="utf-8-sig")
    x = x.dropna(subset=["c"]).sort_values("date")
    c = x["c"].astype(float)
    if len(c) < 60:
        raise RuntimeError("加權指數資料不足 60 天")
    ma = c.tail(60).mean()
    return {"date": str(x["date"].iloc[-1]), "close": round(float(c.iloc[-1]), 2), "ma60": round(float(ma), 2),
            "gap": round(float(c.iloc[-1] / ma - 1) * 100, 1), "open": bool(c.iloc[-1] > ma)}


def weekly_list(hist, day):
    h = hist[hist["date"] <= day].copy()
    recent = h[h["date"] > day - pd.Timedelta(days=45)]
    val = (recent["close"] * recent["volume"] / 1e8).groupby(recent["code"]).apply(lambda s: s.tail(20).mean())
    info = h.sort_values("date").drop_duplicates("code", keep="last").set_index("code")
    codes = [c for c in val[val >= MIN_VAL * 0.8].index if c in info.index]
    tick = {c: c + (".TW" if info.loc[c, "market"] == "上市" else ".TWO") for c in codes}
    print(f"強勢股名單：下載 {len(codes)} 檔近兩年日K（Yahoo）...")
    with ThreadPoolExecutor(4) as ex:
        got = dict(zip(codes, ex.map(fetch_yahoo, tick.values())))
    frames = {c: d for c, d in got.items() if d is not None and len(d)}
    if len(frames) < len(codes) * 0.9:
        raise RuntimeError(f"只抓到 {len(frames)}/{len(codes)} 檔，名單不更新")
    t = score_frame(frames, day)
    if len(t) < 100:                          # Yahoo 還沒有當天資料時會幾乎全空
        raise RuntimeError(f"只有 {len(t)} 檔可評分，名單不更新")
    top = t[t["calm"]].head(LIST_N)
    num = lambda v, n=1: round(float(v), n)  # noqa: E731
    return {"date": f"{day:%Y-%m-%d}", "n": len(t),
            "rows": [[c, info.loc[c, "name"], num(r.close, 2), num(r.score), num(r.hi * 100), num(r.m120 * 100),
                      num(r.m5 * 100), num(r.va)] for c, r in top.iterrows()],
            "score": {c: num(s) for c, s in t["score"].items()}}


def update_strong(hist, data_dir):
    """更新 data/strong.json。燈號每次都算；名單一週一次，失敗時保留上一份。"""
    path = os.path.join(data_dir, "strong.json")
    old = {}
    if os.path.exists(path):
        try:
            old = json.load(open(path, encoding="utf-8"))
        except ValueError:
            old = {}
    out = {"light": old.get("light"), "week": old.get("week")}
    try:
        out["light"] = market_light(data_dir)
    except Exception as e:  # noqa
        print("  大盤燈號更新失敗：", e)
    day = week_end(hist["date"].unique())
    if day is not None and (out["week"] or {}).get("date") != f"{day:%Y-%m-%d}":
        try:
            out["week"] = weekly_list(hist, day)
            print("【強勢股】" + "、".join(f"{r[0]} {r[1]}" for r in out["week"]["rows"]))
        except Exception as e:  # noqa
            print("  強勢股名單更新失敗，沿用上一份：", e)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    return path


if __name__ == "__main__":      # 只用已下載的日K重算（測試用）
    import glob
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    L = []
    for f in sorted(glob.glob(here + "/daily/*.csv"))[:]:
        d = pd.read_csv(f, dtype={"code": str}, encoding="utf-8-sig")
        if len(d):
            d["date"] = pd.Timestamp(os.path.basename(f)[5:13])
            d["market"] = "上市" if "twse_" in f else "上櫃"
            L.append(d)
    H_ = pd.concat(L, ignore_index=True)
    print(update_strong(H_[H_["code"].str.match(r"^[1-9]\d{3}$")], here))
