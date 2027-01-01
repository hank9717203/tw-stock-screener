#!/usr/bin/env python3
"""自動模擬買進（2027-01-01 起）：強勢股名單、隔天開盤直接買。只是模擬，不會送出任何真實委託。

規則與專案回測 backtest_half/strong/run.py 的「直接買」相同：
- 每週名單（strong.py，前 10 檔）出來的那天收盤後，加權在季線（60 日均線）上才排買單，依名次買到滿
- 隔天開盤買；開盤比前一天收盤高 9% 以上算買不到，換下一名
- 收盤比買價低 10%，隔天開盤賣；每週換名單時，強度分數低於 60 或已不在評分範圍，隔天開盤賣；不設停利

舊規則（波段名單、等回到前一天收盤價才買、停利 20%／停損 10%／抱 20 天）買進的股票照舊規則抱到出場，
紀錄放在狀態檔的 old，成績分開算；持有檔數上限兩邊合計。

- 狀態存在 data/autosim.json，網頁是 autosim.html
- 同一天重跑（例如名單第一次沒抓到）會從前一天的狀態重算當天，不會重複下單
- python autosim.py --replay 用 data/daily 加上 Yahoo 日K重跑新規則，結果寫到 data/autosim_replay.json
"""
import copy
import json
import os
import sys

import numpy as np
import pandas as pd

import screener as s

CFG = {
    "budget": 20000,     # 每檔金額
    "max_pos": 6,        # 最多同時持有（含舊規則留下的）
    "gap": 9,            # 開盤漲這麼多 % 以上算買不到
    "sl": 10,            # 收盤比買價低這麼多 %，隔天賣
    "score": 60,         # 強度分數低於這個，隔天賣
    "judge": 20,         # 選出後第幾個交易日判定「看對／看錯」
    "disc": 6,           # 手續費折數（與模擬下單頁預設相同）
    "review": 20,        # 做滿幾筆檢討
}


def fee(amt, cfg):
    return max(20, int(amt * 0.001425 * cfg["disc"] / 10))


def new_state(cfg=None, old=None):
    return {"rule": "strong", "cfg": dict(cfg or CFG), "date": old["date"] if old else None, "start": None, "seq": 1,
            "list_date": None, "orders": [], "positions": [], "trades": [], "picks": [], "old": old}


def migrate(st):
    """舊規則的狀態 → 新規則；還沒成交的舊買單取消，持股留在 old。"""
    if st.get("rule") == "strong":
        return st
    old = {k: v for k, v in st.items() if k != "prev"}
    for o in old["orders"]:
        for pk in old["picks"]:
            if pk["id"] == o["pick"]:
                pk.update(result="canceled", why="改用新規則，取消")
    old["orders"] = []
    out = new_state(old=old)
    out["bull"] = old.get("bull")
    return out


def _num(x, p=2):
    return None if x is None or pd.isna(x) else round(float(x), p)


def is_bull(index):
    return bool(index["ma60"] and index["close"] > index["ma60"])


def sell(st, p, px, day, why):
    cfg, amt = st["cfg"], px * p["shares"]
    net = amt - fee(amt, cfg) - int(amt * 0.003)
    t = dict(p, exit_date=day, exit=_num(px), why=why, pl=round(net - p["cost"]), plp=_num((net / p["cost"] - 1) * 100))
    st["trades"].append(t)
    for pk in st["picks"]:
        if pk["id"] == p["pick"]:
            pk.update(result="closed", pl=t["pl"], plp=t["plp"], why=why, exit_date=day)


def judge(st, bars, index):
    """選股成績：選出那天收盤到今天，和加權指數比"""
    for pk in st["picks"]:
        if pk.get("done"):
            continue
        pk["n"] += 1
        b = bars.get(pk["code"])
        if b:
            pk["last"] = b["c"]
        pk["ret"] = _num((pk["last"] / pk["close"] - 1) * 100)
        pk["mkt"] = _num((index["close"] / pk["index"] - 1) * 100)
        if pk["n"] >= st["cfg"]["judge"]:
            pk["done"] = True
            pk["right"] = bool(pk["ret"] > pk["mkt"])


def step_old(st, day, bars, index):
    """舊規則：只處理已經持有的股票（盤中碰到停損／停利就賣、抱滿天數隔天開盤賣），不再買新的。"""
    cfg, keep = st["cfg"], []
    for p in st["positions"]:
        b = bars.get(p["code"])
        if not b:
            keep.append(p)
            continue
        p["days"] += 1
        p["last"], p["last_date"] = b["c"], day
        px = why = None
        if p.get("sell_open"):
            px, why = b["o"], p["sell_open"]
        elif b["l"] <= p["stop"]:
            px, why = min(b["o"], p["stop"]), "停損"
        elif b["h"] >= p["target"]:
            px, why = max(b["o"], p["target"]), "停利"
        if px is not None and b["h"] <= b["dn"]:      # 整天鎖跌停，賣不掉
            p["sell_open"], px = why, None
        if px is not None:
            sell(st, p, px, day, why)
            continue
        if not p.get("sell_open") and p["days"] >= cfg["hold"]:
            p["sell_open"] = "到期"
        keep.append(p)
    st["positions"] = keep
    judge(st, bars, index)
    st["date"], st["bull"] = day, is_bull(index)


def step(st, day, bars, week, index):
    """新規則推進一個交易日。bars：{代號: {o,h,l,c,pc,dn}}（pc＝前一天收盤、dn＝跌停價）；
    week：今天收盤後要用的強勢股名單（strong.json 的 week，沒有新名單就是 None）；index：{"close", "ma60"}。"""
    cfg = st["cfg"]
    st["start"] = st["start"] or day
    if st["old"]:
        step_old(st["old"], day, bars, index)
    pick_by = {p["id"]: p for p in st["picks"]}
    held_old = {p["code"] for p in st["old"]["positions"]} if st["old"] else set()

    # 1. 開盤：先賣昨晚決定要賣的
    keep = []
    for p in st["positions"]:
        b = bars.get(p["code"])
        if p.get("sell_open") and b and b["h"] > b["dn"]:       # 沒交易或整天鎖跌停就再等一天
            sell(st, p, b["o"], day, p["sell_open"])
        else:
            keep.append(p)
    st["positions"] = keep

    # 2. 開盤：依名次買到滿，前面的買不到就換下一名
    for o in st["orders"]:
        pk, b = pick_by[o["pick"]], bars.get(o["code"])
        if len(st["positions"]) + len(held_old) >= cfg["max_pos"]:
            pk.update(result="full", why=f"已滿 {cfg['max_pos']} 檔")
        elif not b:
            pk.update(result="missed", why="當天沒有成交")
        elif b["o"] / b["pc"] - 1 >= cfg["gap"] / 100:
            pk.update(result="missed", why=f"開盤就漲 {(b['o'] / b['pc'] - 1) * 100:.1f}%，買不到")
        else:
            cost = b["o"] * o["shares"]
            st["positions"].append({
                "pick": o["pick"], "code": o["code"], "name": o["name"], "shares": o["shares"], "entry": _num(b["o"]),
                "entry_date": day, "cost": round(cost + fee(cost, cfg)), "stop": _num(b["o"] * (1 - cfg["sl"] / 100)),
                "score": o["score"], "days": -1, "last": b["c"], "last_date": day, "bull": pk["bull"]})
            pk.update(result="open", entry=_num(b["o"]), entry_date=day, why="")
    st["orders"] = []

    # 3. 收盤：停損
    for p in st["positions"]:
        b = bars.get(p["code"])
        if not b:
            continue
        p["days"] += 1
        p["last"], p["last_date"] = b["c"], day
        if b["c"] < p["entry"] * (1 - cfg["sl"] / 100) and not p.get("sell_open"):
            p["sell_open"] = "停損"
    judge(st, bars, index)

    # 4. 有新的每週名單：檢查轉弱、排隔天買單
    bull = is_bull(index)
    if week:
        st["list_date"] = week["date"]
        for p in st["positions"]:
            p["score"] = week["score"].get(p["code"])
            if not p.get("sell_open") and not (p["score"] is not None and p["score"] >= cfg["score"]):
                p["sell_open"] = "轉弱"
        held = {p["code"] for p in st["positions"] if not p.get("sell_open")} | held_old
        slots = cfg["max_pos"] - len(held)
        waiting = {pk["code"] for pk in st["picks"] if not pk.get("done")}
        for rank, r in enumerate(week["rows"], 1):
            code, b = r[0], bars.get(r[0])
            shares = int(cfg["budget"] // b["c"]) if b else 0
            if code in held or not shares:
                continue
            if not (bull and slots > 0):                        # 沒要下單：前 max_pos 名仍記錄看得準不準
                if rank > cfg["max_pos"] or code in waiting:
                    continue
            pk = {"id": st["seq"], "date": day, "code": code, "name": r[1], "rank": rank, "score": r[3],
                  "close": b["c"], "last": b["c"], "index": index["close"], "bull": bull, "n": 0, "ret": 0.0, "mkt": 0.0,
                  "result": "order" if bull and slots > 0 else "full" if bull else "bear",
                  "why": "" if bull and slots > 0 else f"已滿 {cfg['max_pos']} 檔" if bull else "大盤在季線下，不買"}
            st["seq"] += 1
            st["picks"].append(pk)
            if pk["result"] == "order":
                st["orders"].append({"pick": pk["id"], "code": code, "name": r[1], "rank": rank, "score": r[3], "close": b["c"],
                                     "shares": shares, "backup": len(st["orders"]) >= slots})
    st["date"], st["bull"] = day, bull
    st["light"] = {"close": _num(index["close"]), "ma60": _num(index["ma60"])}
    return st


# ---------------------------------------------------------------- 資料
def build_days(hist, after=None):
    """把日K整理成 {日期: {代號: bar}}，只輸出 after 之後的日期。"""
    out = {}
    h = hist[hist["code"].str.match(r"^[1-9]\d{3}$")].dropna(subset=["close", "high", "low"]).sort_values(["code", "date"])
    pc = h.groupby("code")["close"].shift()
    x = h.assign(pc=pc, open=h["open"].fillna(h["close"]))
    x = x[x["pc"].notna() & (x["volume"] > 0)]
    if after is not None:
        x = x[x["date"] > after]
    for d, c, o, hi, lo, cl, p in zip(x["date"], x["code"], x["open"], x["high"], x["low"], x["close"], x["pc"]):
        out.setdefault(d, {})[c] = {"o": float(o), "h": float(hi), "l": float(lo), "c": float(cl), "pc": float(p),
                                    "dn": float(s.limit_prices(p)[1])}
    return out


def load_index(data_dir):
    x = pd.read_csv(os.path.join(data_dir, "index", "twse.csv"), encoding="utf-8-sig")
    x = x.dropna(subset=["c"]).drop_duplicates("date", keep="last").sort_values("date")
    ma = x["c"].rolling(60).mean()
    return {d: {"close": float(c), "ma60": None if pd.isna(m) else float(m)} for d, c, m in zip(x["date"], x["c"], ma)}


def run(st, days, index, week_for):
    """week_for(日期字串, 狀態) → 那天收盤後要用的新名單或 None"""
    for d in sorted(days):
        key = f"{d:%Y-%m-%d}"
        if key not in index:
            print(f"  自動模擬：{key} 沒有加權指數收盤，先停在前一天")
            break
        cur = {k: v for k, v in st.items() if k != "prev"}
        prev = copy.deepcopy(cur)
        st = step(cur, key, days[d], week_for(key, cur), index[key])
        st["prev"] = prev
    return st


def summary(st):
    """看對／做對 的統計（網頁直接顯示，不在前端重算）"""
    cfg, tr = st["cfg"], st["trades"]
    done = [p for p in st["picks"] if p.get("done")]
    grid = {"看對做對": 0, "看對做錯": 0, "看對沒買到": 0, "看錯做對": 0, "看錯做錯": 0, "看錯沒買到": 0}
    for p in done:
        if p["result"] in ("closed", "missed"):
            grid[("看對" if p["right"] else "看錯") +
                 ("沒買到" if p["result"] == "missed" else "做對" if p["pl"] > 0 else "做錯")] += 1
    ex = [p["ret"] - p["mkt"] for p in done]
    unreal = 0
    for p in st["positions"]:
        amt = p["last"] * p["shares"]
        p["upl"] = round(amt - fee(amt, cfg) - int(amt * 0.003) - p["cost"])
        p["uplp"] = _num(p["upl"] / p["cost"] * 100)
        unreal += p["upl"]
    return {"picks": len(st["picks"]), "judged": len(done), "right": sum(p["right"] for p in done),
            "excess": _num(np.mean(ex)) if ex else None, "grid": grid,
            "trades": len(tr), "wins": sum(t["pl"] > 0 for t in tr), "pl": sum(t["pl"] for t in tr), "unreal": unreal}


def save(st, path):
    st["summary"] = summary(st)
    if st.get("old"):
        st["old"]["summary"] = summary(st["old"])
    with open(path, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, separators=(",", ":"))
    return path


def update_autosim(hist, data_dir, now=None):
    """每日排程呼叫，要在 strong.json 更新之後。now：台北時間。
    隔天 08:30 前重跑可以重算當天（名單可能晚一點才抓到），之後買單就定案。"""
    path = os.path.join(data_dir, "autosim.json")
    last = pd.Timestamp(hist["date"].max())
    now = pd.Timestamp(now) if now is not None else pd.Timestamp.now(tz="Asia/Taipei").tz_localize(None)
    st = new_state()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        if st["date"] == f"{last:%Y-%m-%d}" and now < last + pd.Timedelta(hours=32.5) and st.get("prev"):
            st = st["prev"]                                      # 同一天重跑：從前一天的狀態重算
    st = migrate(st)
    st["cfg"] = dict(CFG)                                        # 改規則後從下一個交易日起生效
    try:
        with open(os.path.join(data_dir, "strong.json"), encoding="utf-8") as f:
            week = json.load(f)["week"]
    except (OSError, ValueError, KeyError):
        week = None

    def week_for(key, cur):
        # 只在最新交易日用名單（買單一定是前一晚寫好的）；超過 7 天的舊名單不用
        if not week or key != f"{last:%Y-%m-%d}" or week["date"] == cur["list_date"] or week["date"] > key:
            return None
        return week if (last - pd.Timestamp(week["date"])).days <= 7 else None

    # 第一次執行從最新交易日開始；之後補跑漏掉的日子
    after = pd.Timestamp(st["date"]) if st["date"] else last - pd.Timedelta(days=1)
    if last > after:
        st = run(st, build_days(hist, after), load_index(data_dir), week_for)
    save(st, path)
    print(f"【自動模擬】{st['date']} 隔天買單：" +
          ("、".join(f"{o['code']} {o['name']}×{o['shares']}股" for o in st["orders"] if not o["backup"]) or "無"))
    return path


def weekly_lists(hist, start):
    """歷史重跑用：每週最後一個交易日的強勢股名單 {日期字串: week}，與 strong.weekly_list 同一套算法。"""
    from concurrent.futures import ThreadPoolExecutor

    import strong
    cal = sorted(hist["date"].unique())
    ends = [d for d, n in zip(cal, cal[1:] + [None])
            if d >= start and (n is None and d.weekday() >= 4 or n is not None and n.isocalendar()[1] != d.isocalendar()[1])]
    h = hist.sort_values(["code", "date"])
    val = (h["close"] * h["volume"] / 1e8).groupby(h["code"]).rolling(20, min_periods=15).mean().groupby(level=0).max()
    codes = list(val[val >= strong.MIN_VAL].index)
    info = h.drop_duplicates("code", keep="last").set_index("code")
    with ThreadPoolExecutor(8) as ex:
        got = dict(zip(codes, ex.map(lambda c: strong.fetch_yahoo(c + info.loc[c, "suffix"]), codes)))
    frames = {c: d for c, d in got.items() if d is not None and len(d)}
    print(f"Yahoo 日K {len(frames)}/{len(codes)} 檔，名單 {len(ends)} 週")
    out = {}
    for d in ends:
        t = strong.score_frame(frames, d)
        if len(t) >= 100:
            out[f"{d:%Y-%m-%d}"] = {"date": f"{d:%Y-%m-%d}", "score": {c: round(float(v), 1) for c, v in t["score"].items()},
                                    "rows": [[c, info.loc[c, "name"], float(r.close), round(float(r.score), 1)]
                                             for c, r in t[t["calm"]].head(strong.LIST_N).iterrows()]}
    return out


def load_hist():
    import glob
    L = []
    for f in sorted(glob.glob(os.path.join(s.DAILY_DIR, "*_*.csv"))):
        d = pd.read_csv(f, dtype={"code": str}, encoding="utf-8-sig")
        if len(d):
            d["date"], d["suffix"] = pd.Timestamp(f[-12:-4]), ".TW" if "twse_" in f else ".TWO"
            L.append(d)
    h = pd.concat(L, ignore_index=True)
    return h[h["code"].str.match(r"^[1-9]\d{3}$")]


def replay(hist, lists, index, cfg=None):
    first = min(d for d, v in index.items() if v["ma60"])        # 從算得出季線的那天開始
    days = {d: v for d, v in build_days(hist).items() if f"{d:%Y-%m-%d}" >= first}
    return run(new_state(dict(CFG, **(cfg or {}))), days, index, lambda key, cur: lists.get(key))


if __name__ == "__main__":
    if "--replay" in sys.argv:
        H_, ix = load_hist(), load_index(s.DATA_DIR)
        st_ = replay(H_, weekly_lists(H_, pd.Timestamp(min(d for d, v in ix.items() if v["ma60"]))), ix)
        st_.pop("prev", None)
        print(save(st_, os.path.join(s.DATA_DIR, "autosim_replay.json")))
        print(json.dumps(st_["summary"], ensure_ascii=False, indent=1))
    else:
        update_autosim(load_hist(), s.DATA_DIR)
