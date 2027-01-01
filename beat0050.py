#!/usr/bin/env python3
"""贏 0050 比較（2026-12-31 收盤起算，模擬）：純抱 0050、70% 0050＋30% 強勢 10 檔、100% 強勢 10 檔。

強勢 10 檔的規則與專案回測 beat_0050/ 相同：
- 每週名單（strong.py）出來那天收盤後決定，隔天開盤依名次買，最多 10 檔，每檔＝這組資金的 1/10；不看季線
- 開盤比前一天收盤高 9% 以上算買不到，換下一名；沒買股票的錢全部放 0050
- 收盤（含息）比買價低 10%，或換名單時強度低於 60／不在評分範圍，隔天開盤賣；不設停利
- 每年第一個交易日把 70／30 調回原比例
所有報酬都含息（Yahoo 還原價；抓不到時用當天原始價，會漏算除權息），並扣手續費 6 折、證交稅與滑價。

狀態存在 data/beat0050.json。同一天重跑會從前一天的狀態重算，不會重複買賣。
"""
import copy
import json
import os

import pandas as pd

CASH = 1_000_000
W = 0.3              # 強勢股占比
K, GAP, SL, SCORE = 10, 0.09, 0.10, 60
FEE = 0.001425 * 0.6
BUY, SELL = FEE + 0.001, FEE + 0.003 + 0.001              # 股票：手續費、證交稅、滑價 0.1%
EBUY, ESELL = FEE + 0.0005, FEE + 0.001 + 0.0005          # 0050：證交稅 0.1%、滑價 0.05%
ETF = "0050"


def new_state(day):
    """三組都在 day 收盤把錢全部放進 0050（強勢股等第一份名單）。"""
    v = 1 - EBUY
    return {"start": day, "date": day, "list_date": None, "etf": v, "strong": v, "mix": v, "core": (1 - W) * v, "sat": W * v,
            "idle": v, "pos": [], "orders": [], "trades": [], "hist": [[day, v, v, v]]}


def step(st, day, f, bars, week):
    """推進一個交易日。f：{代號: (隔夜倍率, 盤中倍率)}（含息）；bars：{代號: {o,h,l,c,pc,dn}} 原始價；week：今天收盤後的新名單或 None。"""
    on, intr = f[ETF]
    before = st["strong"]
    if day[:4] != st["date"][:4]:                              # 每年第一個交易日開盤調回 70／30
        t = st["core"] + st["sat"]
        t -= abs(st["sat"] - W * t) * (EBUY + ESELL)
        st["core"], st["sat"] = t * (1 - W), t * W
    # 開盤：先賣
    st["idle"] *= on
    keep = []
    for p in st["pos"]:
        x, b = f.get(p["code"]), bars.get(p["code"])
        if x:
            p["v"] *= x[0]
            p["r"] *= x[0]
        if p.get("sell") and x and b and b["h"] > b["dn"]:     # 沒交易或整天鎖跌停就再等一天
            got = p["v"] * (1 - SELL)
            st["idle"] += got * (1 - EBUY)
            st["trades"].append({"code": p["code"], "name": p["name"], "in": p["in"], "out": day, "why": p["sell"],
                                 "ret": round((got / p["cost"] - 1) * 100, 2)})
        else:
            keep.append(p)
    st["pos"] = keep
    # 開盤：依名次買到滿
    for o in st["orders"]:
        b, x = bars.get(o["code"]), f.get(o["code"])
        if len(st["pos"]) >= K:
            break
        if not b or not x or b["o"] / b["pc"] - 1 >= GAP:
            continue
        a = min(st["idle"], before / K)                        # 每檔＝前一天收盤淨值的 1/10
        if a < before / K * 0.3:
            break
        st["idle"] -= a
        a *= 1 - ESELL
        st["pos"].append({"code": o["code"], "name": o["name"], "in": day, "px": b["o"], "cost": a, "v": a / (1 + BUY), "r": 1.0,
                          "score": o["score"]})
    st["orders"] = []
    # 收盤
    st["idle"] *= intr
    for p in st["pos"]:
        x, b = f.get(p["code"]), bars.get(p["code"])
        if x:
            p["v"] *= x[1]
            p["r"] *= x[1]
        if b:
            p["last"] = b["c"]
        if p["r"] < 1 - SL and not p.get("sell"):
            p["sell"] = "停損"
    st["strong"] = st["idle"] + sum(p["v"] for p in st["pos"])
    st["etf"] *= on * intr
    st["core"] *= on * intr
    st["sat"] *= st["strong"] / before
    st["mix"] = st["core"] + st["sat"]
    if week:
        st["list_date"] = week["date"]
        for p in st["pos"]:
            p["score"] = week["score"].get(p["code"])
            if not p.get("sell") and not (p["score"] is not None and p["score"] >= SCORE):
                p["sell"] = "轉弱"
        held = {p["code"] for p in st["pos"]}
        st["orders"] = [{"code": r[0], "name": r[1], "score": r[3]} for r in week["rows"] if r[0] not in held]
    st["date"] = day
    st["hist"].append([day, round(st["etf"], 5), round(st["mix"], 5), round(st["strong"], 5)])
    return st


def raw_etf(data_dir, day):
    """data/daily 裡 0050 當天的 (開, 收)。"""
    p = os.path.join(data_dir, "daily", f"twse_{day:%Y%m%d}.csv")
    x = pd.read_csv(p, dtype={"code": str}, encoding="utf-8-sig").set_index("code")
    return float(x.loc[ETF, "open"]), float(x.loc[ETF, "close"])


def factors(codes, day, prev, bars, yahoo):
    """每檔的 (隔夜, 盤中) 倍率。兩天都有 Yahoo 還原價就用它，否則用原始價。"""
    out = {}
    for c in codes:
        y, b = yahoo.get(c), bars.get(c)
        if y is not None and day in y.index and prev in y.index:
            t, q = y.loc[day], y.loc[prev]
            out[c] = (float(t["open"] * t["adj"] / t["close"] / q["adj"]), float(t["close"] / t["open"]))
        elif b:
            out[c] = (b["o"] / b["pc"], b["c"] / b["o"])
    return out


def old_sim(data_dir, st):
    """現有的自動模擬（最多 6 檔、每檔 2 萬）：同一段時間的損益 ÷ 12 萬。"""
    try:
        with open(os.path.join(data_dir, "autosim.json"), encoding="utf-8") as f:
            a = json.load(f)
        pl = sum(x["summary"]["pl"] + x["summary"]["unreal"] for x in (a, a.get("old")) if x)
        cap = a["cfg"]["budget"] * a["cfg"]["max_pos"]
    except (OSError, ValueError, KeyError, TypeError):
        return
    st.setdefault("auto_base", pl if st["date"] == st["start"] else 0)
    st["auto"] = {"date": a["date"], "pl": pl - st["auto_base"], "cap": cap, "ret": round((pl - st["auto_base"]) / cap * 100, 2)}


def update_beat(hist, data_dir, now=None):
    """每日排程呼叫，要在 strong.json、autosim.json 更新之後。"""
    from autosim import build_days
    from strong import fetch_yahoo
    path = os.path.join(data_dir, "beat0050.json")
    last = pd.Timestamp(hist["date"].max())
    now = pd.Timestamp(now) if now is not None else pd.Timestamp.now(tz="Asia/Taipei").tz_localize(None)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        if st["date"] == f"{last:%Y-%m-%d}" and now < last + pd.Timedelta(hours=32.5) and st.get("prev"):
            st = st["prev"]                                    # 同一天重跑：從前一天的狀態重算
    else:
        st = new_state(f"{last:%Y-%m-%d}")
    with open(os.path.join(data_dir, "strong.json"), encoding="utf-8") as f:
        week = json.load(f).get("week")
    prev = pd.Timestamp(st["date"])
    days = build_days(hist, prev)
    if days:
        market = hist.drop_duplicates("code", keep="last").set_index("code")["market"]
        codes = {p["code"] for p in st["pos"]} | {o["code"] for o in st["orders"]}
        yahoo = {c: fetch_yahoo(c + (".TW" if c == ETF or market.get(c) == "上市" else ".TWO")) for c in codes | {ETF}}
        miss = [c for c, y in yahoo.items() if y is None]
        if miss:
            print("  贏0050比較：Yahoo 抓不到，改用原始價：", "、".join(miss))
    for d in sorted(days):
        bars = days[d]
        (_, pc), (o, c) = raw_etf(data_dir, prev), raw_etf(data_dir, d)
        bars[ETF] = {"o": o, "c": c, "pc": pc}
        key = f"{d:%Y-%m-%d}"
        # 只在最新交易日用名單（買單一定是前一晚寫好的）；超過 7 天的舊名單不用
        w = week if week and d == last and week["date"] != st["list_date"] and week["date"] <= key \
            and (d - pd.Timestamp(week["date"])).days <= 7 else None
        cur = {k: v for k, v in st.items() if k != "prev"}
        old = copy.deepcopy(cur)
        st = step(cur, key, factors(codes | {ETF}, d, prev, bars, yahoo), bars, w)
        st["prev"] = old
        prev = d
    old_sim(data_dir, st)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, separators=(",", ":"))
    print(f"【贏0050比較】{st['date']} 0050 {st['etf'] - 1:+.2%}、70/30 {st['mix'] - 1:+.2%}、強勢10檔 {st['strong'] - 1:+.2%}，持股 {len(st['pos'])} 檔")
    return path
