# -*- coding: utf-8 -*-
"""
停利 / 停損回測
==============
python backtest_tpsl.py [--tp 20] [--sl 10] [--data DIR]

規則：
- 訊號：收盤後符合策略條件（與 backtest.py / 網頁預設相同）
- 進場：隔一個交易日開盤價
- 出場：之後每天（含進場當天）先看最高價是否 ≥ 進場價×(1+tp)，最低價是否 ≤ 進場價×(1−sl)
  * 同一天兩個價位都碰到 → 算停損（保守）
  * 開盤就跳空越過價位 → 以開盤價出場（跳空停損會虧超過 sl）
- 資料結束時還沒碰到任一價位 → 列為「未結束」，以最後收盤價計算浮動損益，不算進勝率
- 交易成本：手續費 0.1425%×2 + 證交稅 0.3%（約 0.585%），另列扣成本後的期望值
- 同一檔股票持有中又出現訊號：「全部訊號」照算；「不重複進場」只取持有期間外的訊號
價格未做除權息還原：除息日的跳空可能被誤判成停損。
"""
import argparse
import glob
import os
import re

import numpy as np
import pandas as pd

import screener as s
from backtest import strategies

BASE = os.path.dirname(os.path.abspath(__file__))
COST = 0.1425 * 2 + 0.3  # %


def load(data_dir):
    frames = []
    for f in sorted(glob.glob(os.path.join(data_dir, "daily", "*.csv"))):
        m = re.match(r"(twse|tpex)_(\d{8})\.csv$", os.path.basename(f))
        if not m:
            continue
        df = pd.read_csv(f, dtype={"code": str})
        if len(df):
            df["date"] = pd.Timestamp(m.group(2))
            frames.append(df)
    h = pd.concat(frames, ignore_index=True)
    ch = []
    for f in sorted(glob.glob(os.path.join(data_dir, "chips", "*.csv"))):
        m = re.match(r"(twse|tpex)_(\d{8})\.csv$", os.path.basename(f))
        if m:
            df = pd.read_csv(f, dtype={"code": str})
            df["date"] = pd.Timestamp(m.group(2))
            ch.append(df)
    if ch:
        h = h.merge(pd.concat(ch).drop_duplicates(["code", "date"]), on=["code", "date"], how="left")
    h = h[h["code"].str.match(r"^[1-9]\d{3}$")]
    return h.drop_duplicates(["code", "date"]).sort_values(["code", "date"])


def simulate(o, hi, lo, c, i, tp, sl):
    """訊號在第 i 天收盤，第 i+1 天開盤進場。回傳 (結果, 報酬%, 持有天數)。"""
    n = len(c)
    if i + 1 >= n or not np.isfinite(o[i + 1]) or o[i + 1] <= 0:
        return None
    e = o[i + 1]
    up, dn = e * (1 + tp / 100), e * (1 - sl / 100)
    for j in range(i + 1, n):
        if j > i + 1 and o[j] <= dn:
            return "loss", (o[j] / e - 1) * 100, j - i
        if j > i + 1 and o[j] >= up:
            return "win", (o[j] / e - 1) * 100, j - i
        if lo[j] <= dn:
            return "loss", -sl, j - i
        if hi[j] >= up:
            return "win", tp, j - i
    return "open", (c[-1] / e - 1) * 100, n - 1 - i


def run(h, tp, sl, warmup=125):
    rows = []
    for code, g in h.groupby("code"):
        g = g.dropna(subset=["close", "high", "low"]).reset_index(drop=True)
        if len(g) < warmup + 2:
            continue
        m, _ = s.metrics_frame(g)
        m["date"] = g["date"]
        T = m.iloc[warmup:]
        o = g["open"].fillna(g["close"]).to_numpy(float)
        hi, lo, c = (g[k].to_numpy(float) for k in ("high", "low", "close"))
        for name, mk in strategies(T).items():
            if name.startswith("全市場"):
                continue
            busy_until = -1
            for i in np.flatnonzero(mk.fillna(False).to_numpy()) + warmup:
                r = simulate(o, hi, lo, c, i, tp, sl)
                if r is None:
                    continue
                dedup = i > busy_until
                if dedup:
                    busy_until = i + r[2]
                rows.append(dict(strategy=name, code=code, date=g["date"].iloc[i], result=r[0],
                                 ret=r[1], days=r[2], dedup=dedup))
    return pd.DataFrame(rows), h["date"].min(), h["date"].max()


def summarize(t):
    out = []
    for (name, mode), x in [((n, "全部訊號"), x) for n, x in t.groupby("strategy")] + \
                           [((n, "不重複進場"), x[x.dedup]) for n, x in t.groupby("strategy")]:
        cl = x[x.result != "open"]
        op = x[x.result == "open"]
        w = (cl.result == "win").sum()
        out.append({"策略": name, "模式": mode, "訊號": len(x), "已出場": len(cl), "停利": w,
                    "停損": len(cl) - w, "勝率%": w / len(cl) * 100 if len(cl) else np.nan,
                    "平均持有天": cl.days.mean(), "期望值%": cl.ret.mean(),
                    "扣成本期望值%": cl.ret.mean() - COST, "未結束": len(op),
                    "未結束平均浮動%": op.ret.mean() if len(op) else np.nan})
    return pd.DataFrame(out).sort_values(["策略", "模式"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tp", type=float, default=20)
    ap.add_argument("--sl", type=float, default=10)
    ap.add_argument("--data", default=os.path.join(BASE, "data"))
    ap.add_argument("--hist", default="", help="改用長格式日K檔（code,date,open,high,low,close,volume），例如 Yahoo 下載的 history.csv.gz；沒有籌碼資料")
    ap.add_argument("--start", default="", help="只統計這天之後的訊號")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    if a.hist:
        h = pd.read_csv(a.hist, dtype={"code": str}, parse_dates=["date"])
        h = h[h["code"].str.match(r"^[1-9]\d{3}$")].drop_duplicates(["code", "date"]).sort_values(["code", "date"])
        h = h[(h["volume"] > 0) & (h["high"] > 0)]  # 停牌日
    else:
        h = load(a.data)
    t, d0, d1 = run(h, a.tp, a.sl)
    if a.start:
        t = t[t["date"] >= a.start]
    print(f"資料：{d0:%Y-%m-%d} ～ {d1:%Y-%m-%d}（前 125 個交易日當暖機，不產生訊號）")
    print(f"停利 +{a.tp:g}% / 停損 −{a.sl:g}%，隔日開盤進場，同日雙觸算停損\n")
    with pd.option_context("display.width", 250, "display.unicode.east_asian_width", True,
                           "display.max_columns", 20):
        print(summarize(t).round(2).to_string(index=False))
        cl = t[(t.result != "open") & t.dedup]
        if t["date"].dt.year.nunique() > 1:
            y = cl.groupby(["strategy", cl["date"].dt.year]).agg(
                筆數=("ret", "size"), 勝率=("result", lambda r: (r == "win").mean() * 100), 期望值=("ret", "mean"))
            print("\n各年度（不重複進場、已出場）")
            print(y.round(1).unstack(0).to_string())
    if a.out:
        t.to_csv(a.out, index=False, encoding="utf-8-sig")


if __name__ == "__main__":
    main()
