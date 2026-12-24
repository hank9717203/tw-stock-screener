# -*- coding: utf-8 -*-
"""
選股策略回測（用 data/daily 裡已下載的日K）
==========================================
python backtest.py

對每個交易日、每檔股票套用策略，統計訊號出現後 5 日、10 日的報酬，
並和「同一天全市場（量 > 500 張）的平均」比較，扣掉大盤漲跌的影響。
大戶持股沒有歷史資料，所以「原始條件」回測時不含大戶條件。
"""
import glob
import os
import re

import numpy as np
import pandas as pd

import screener as s

BASE = os.path.dirname(os.path.abspath(__file__))


def load_all():
    frames = []
    for f in sorted(glob.glob(os.path.join(BASE, "data", "daily", "*.csv"))):
        m = re.match(r"(twse|tpex)_(\d{8})\.csv$", os.path.basename(f))
        if not m:
            continue
        df = pd.read_csv(f, dtype={"code": str})
        if len(df):
            df["date"] = pd.Timestamp(m.group(2))
            frames.append(df)
    h = pd.concat(frames, ignore_index=True)
    ch = []
    for f in sorted(glob.glob(os.path.join(BASE, "data", "chips", "*.csv"))):
        m = re.match(r"(twse|tpex)_(\d{8})\.csv$", os.path.basename(f))
        if m:
            df = pd.read_csv(f, dtype={"code": str})
            df["date"] = pd.Timestamp(m.group(2))
            ch.append(df)
    if ch:
        h = h.merge(pd.concat(ch).drop_duplicates(["code", "date"]), on=["code", "date"], how="left")
    h = h[h["code"].str.match(r"^[1-9]\d{3}$")]
    return h.sort_values(["code", "date"])


def build_panel(h, warmup=125):
    out = []
    for code, g in h.groupby("code"):
        g = g.dropna(subset=["close", "high", "low"]).reset_index(drop=True)
        if len(g) < warmup + 15:
            continue
        m, _ = s.metrics_frame(g)
        c = g["close"]
        m["fwd5"] = (c.shift(-5) / c - 1) * 100
        m["fwd10"] = (c.shift(-10) / c - 1) * 100
        m["mfe10"] = (g["high"][::-1].rolling(10).max()[::-1].shift(-1) / c - 1) * 100  # 10 日內最高漲幅
        m["code"], m["date"] = code, g["date"]
        out.append(m.iloc[warmup:])
    return pd.concat(out, ignore_index=True).dropna(subset=["fwd10"])


def strategies(T):
    liq = T["vol"] > 500
    orig = ((T["vol"] > 1000) & (T["ry"] >= 2) & (T["r20"] >= 1.5) & (T["pos"] >= 60) & (T["ma20s"] >= -0.3)
            & T["a60"].between(1, 3) & T["d120"].between(0, 10) & ((T["hist"] > 0) | (T["shrink"] >= 2))
            & (T["K"] > T["D"]) & (T["xago"] < 3))
    # 與 screener.BASE_RULES 相同的條件（向量化版本）
    base = (liq & (T["dd60"] <= -20) & (T["hl"] > 0) & T["a20"].between(1, 3) & (T["ma20s"] > T["ma20s_prev"])
            & (T["dry"] <= 0.8) & ((T["hist"] > 0) | (T["difup"] >= 3)) & (T["chg"] >= 2) & (T["pos"] >= 70))
    base_tech = base.copy()
    base = base & (T["i1"] > 0)
    brk = (liq & (T["r20"] >= 2) & (T["brk"] > 0) & (T["chg"] >= 4) & (T["pos"] >= 80)
           & (T["dd60"] <= -15) & (T["hl"] > 0))
    # 與 screener.LOWVOL_RULES 相同：低檔爆量（波段名單）
    lowvol = ((T["vol"] > 1000) & (T["val"] >= 1) & (T["dd60"] <= -20) & (T["up60"] <= 15)
              & (T["r20"] >= 2.5) & (T["chg"] > 0) & (T["pos"] >= 50))
    return {"全市場（量>500張）": liq, "原始條件（不含大戶）": orig, "起漲點（只看技術面）": base_tech,
            "起漲點（打底完成，含法人買超）": base, "帶量突破": brk, "低檔爆量": lowvol,
            "波段名單（打底完成或低檔爆量）": base | lowvol}


def main():
    T = build_panel(load_all())
    liq = T["vol"] > 500
    mkt10 = T[liq].groupby("date")["fwd10"].mean()
    mkt5 = T[liq].groupby("date")["fwd5"].mean()
    hit = T[liq].assign(h=(T.loc[liq, "mfe10"] >= 10) * 100.0).groupby("date")["h"].mean()
    print(f"回測期間（訊號日）：{T['date'].min():%Y-%m-%d} ～ {T['date'].max():%Y-%m-%d}，共 {T['date'].nunique()} 個交易日\n")
    rows = []
    for name, mk in strategies(T).items():
        x = T[mk]
        if not len(x):
            rows.append([name, 0] + [np.nan] * 6)
            continue
        e10 = x["fwd10"] - x["date"].map(mkt10)
        e5 = x["fwd5"] - x["date"].map(mkt5)
        eh = (x["mfe10"] >= 10) * 100 - x["date"].map(hit)
        rows.append([name, len(x), x["fwd5"].mean(), x["fwd10"].mean(), (x["fwd10"] > 0).mean() * 100,
                     e5.mean(), e10.mean(), eh.mean()])
    df = pd.DataFrame(rows, columns=["策略", "訊號數", "5日報酬%", "10日報酬%", "10日勝率%",
                                     "5日超額%", "10日超額%", "10日內曾漲10%機率超額(pp)"])
    with pd.option_context("display.width", 200, "display.unicode.east_asian_width", True):
        print(df.round(2).to_string(index=False))
    print("\n超額 = 訊號股票的報酬 − 同一天全市場平均報酬。樣本期間短，結果只供參考。")


if __name__ == "__main__":
    main()
