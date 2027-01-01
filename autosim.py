#!/usr/bin/env python3
"""自動模擬買進：每天收盤後從波段名單挑最多 3 檔，寫好隔天的買點、停損、股數；
隔天收盤後用當天的開高低收判斷有沒有買到、有沒有出場，並記錄「看對沒有」和「做對沒有」。
只是模擬，不會送出任何真實委託。

- 狀態存在 data/autosim.json，網頁是 autosim.html
- 同一天重跑（例如晚上法人資料補齊後）會從前一天的狀態重算當天，不會重複下單
- python autosim.py --replay 用 data/daily 的歷史日K從頭跑一遍，結果寫到 data/autosim_replay.json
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
    "max_pos": 6,        # 最多同時持有
    "max_new": 3,        # 每天最多寫幾檔
    "limit_up_pct": 0,   # 買進上限 = 訊號日收盤 ×（1 + 這個 %）
    "sl": 10,            # 停損最多 %
    "tp": 20,            # 停利 %
    "hold": 20,          # 最多抱幾個交易日
    "judge": 10,         # 訊號後第幾個交易日判定「看對／看錯」
    "disc": 6,           # 手續費折數（與模擬下單頁預設相同）
    "review": 20,        # 做滿幾筆檢討
}


def fee(amt, cfg):
    return max(20, int(amt * 0.001425 * cfg["disc"] / 10))


def new_state(cfg=None):
    return {"cfg": dict(cfg or CFG), "date": None, "start": None, "seq": 1,
            "orders": [], "positions": [], "trades": [], "picks": []}


def _num(x, p=2):
    return None if x is None or pd.isna(x) else round(float(x), p)


def close_pos(p, px, day, why, cfg):
    amt = px * p["shares"]
    net = amt - fee(amt, cfg) - int(amt * 0.003)
    return dict(p, exit_date=day, exit=_num(px), why=why, pl=round(net - p["cost"]),
                plp=_num((net / p["cost"] - 1) * 100))


def step(st, day, bars, picks, index):
    """把狀態推進一個交易日。
    bars：{代號: {o,h,l,c,v,up,dn}}（up/dn＝當天漲跌停價）；picks：收盤後選出的股票（已排序）；
    index：{"close", "ma60"}。"""
    cfg = st["cfg"]
    st["start"] = st["start"] or day
    pick_by = {p["id"]: p for p in st["picks"]}

    # 1. 持股：先判斷出場（今天才買的不在這裡，零股當天不能賣）
    keep = []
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
            t = close_pos(p, px, day, why, cfg)
            st["trades"].append(t)
            pick_by[p["pick"]].update(result="closed", pl=t["pl"], plp=t["plp"], why=why, exit_date=day)
            continue
        if not p.get("sell_open") and p["days"] >= cfg["hold"]:
            p["sell_open"] = "到期"                    # 隔天開盤賣
        keep.append(p)
    st["positions"] = keep

    # 2. 昨晚寫好的買單
    for o in st["orders"]:
        pk, b = pick_by[o["pick"]], bars.get(o["code"])
        px = None
        if not b:
            miss = "當天沒有成交"
        elif b["o"] <= o["stop"]:
            miss = "開盤就跌破停損價，取消"
        elif b["l"] >= b["up"]:
            miss = "整天鎖漲停，買不到"
        elif b["o"] <= o["limit"]:
            px = b["o"]
        elif b["l"] < o["limit"]:
            px = o["limit"]                            # 要低於限價才算成交，剛好碰到不算
        else:
            miss = f"沒回到買點（最低 {b['l']:g}）"
        if px is None:
            pk.update(result="missed", why=miss)
            continue
        cost = px * o["shares"]
        cost += fee(cost, cfg)
        stop = max(o["stop"], s.tick_round(px * (1 - cfg["sl"] / 100)))
        p = {"pick": o["pick"], "code": o["code"], "name": o["name"], "shares": o["shares"], "entry": _num(px),
             "entry_date": day, "cost": round(cost), "stop": stop, "target": s.tick_round(px * (1 + cfg["tp"] / 100)),
             "days": 0, "last": b["c"], "last_date": day, "bull": pk["bull"]}
        if b["l"] <= stop and b["c"] <= stop:
            p["sell_open"] = "停損"                     # 零股不能當沖，隔天開盤賣
        st["positions"].append(p)
        pk.update(result="open", entry=_num(px), entry_date=day, why="")
    st["orders"] = []

    # 3. 選股成績：訊號日收盤到今天，和加權指數比
    for pk in st["picks"]:
        if pk.get("done"):
            continue
        pk["n"] += 1
        b = bars.get(pk["code"])
        if b:
            pk["last"] = b["c"]
        pk["ret"] = _num((pk["last"] / pk["close"] - 1) * 100)
        pk["mkt"] = _num((index["close"] / pk["index"] - 1) * 100)
        if pk["n"] >= cfg["judge"]:
            pk["done"] = True
            pk["right"] = bool(pk["ret"] > pk["mkt"])

    # 4. 排隔天的買單
    held = {p["code"] for p in st["positions"]}
    recent = {pk["code"] for pk in st["picks"] if not pk.get("done")}    # 判定期內不重複計入
    slots = cfg["max_pos"] - sum(1 for p in st["positions"] if not p.get("sell_open"))
    n = 0
    for c in picks:
        if n >= cfg["max_new"]:
            break
        if c["code"] in held or c["code"] in recent:
            continue
        limit = s.tick_round(c["close"] * (1 + cfg["limit_up_pct"] / 100))
        shares = int(cfg["budget"] // limit)
        if shares < 1:
            continue
        n += 1
        pk = {"id": st["seq"], "date": day, "code": c["code"], "name": c["name"], "types": c["types"],
              "close": _num(c["close"]), "last": _num(c["close"]), "index": index["close"],
              "bull": bool(index["ma60"] and index["close"] > index["ma60"]), "n": 0,
              "ret": 0.0, "mkt": 0.0, "result": "order", "why": ""}
        st["seq"] += 1
        st["picks"].append(pk)
        if slots <= 0:
            pk.update(result="full", why=f"已有 {cfg['max_pos']} 檔，沒下單")
            continue
        slots -= 1
        st["orders"].append({"pick": pk["id"], "code": c["code"], "name": c["name"], "types": c["types"],
                             "close": _num(c["close"]), "limit": limit,
                             "stop": s.tick_round(limit * (1 - cfg["sl"] / 100)),
                             "target": s.tick_round(limit * (1 + cfg["tp"] / 100)), "shares": shares})
    st["date"] = day
    st["bull"] = bool(index["ma60"] and index["close"] > index["ma60"])
    return st


# ---------------------------------------------------------------- 資料
def build_days(hist, after=None):
    """把日K整理成 step 需要的樣子：{日期: (bars, picks)}。after 之後的日期才輸出。"""
    out = {}
    hist = hist[hist["code"].str.match(r"^[1-9]\d{3}$")].sort_values(["code", "date"])
    for code, g in hist.groupby("code"):
        g = g.dropna(subset=["close", "high", "low"]).reset_index(drop=True)
        if len(g) < 2:
            continue
        D, C, H, L, V = g["date"].tolist(), g["close"].tolist(), g["high"].tolist(), g["low"].tolist(), g["volume"].tolist()
        O = g["open"].fillna(g["close"]).tolist()
        want = [i for i in range(1, len(g)) if after is None or D[i] > after]
        # 兩種條件都要收漲、量 > 500 張；第 130 根K棒起才算（與 screener.evaluate 相同），先篩掉不可能的省時間
        maybe = {i for i in want if i >= 129 and C[i] > C[i - 1] and V[i] > 500000}
        m = s.metrics_frame(g)[0] if maybe else None
        for i in want:
            up, dn = s.limit_prices(C[i - 1])
            bars, picks = out.setdefault(D[i], ({}, []))
            if V[i] > 0:
                bars[code] = {"o": O[i], "h": H[i], "l": L[i], "c": C[i], "up": float(up), "dn": float(dn)}
            if i not in maybe:
                continue
            x = m.iloc[i]
            types = s.swing_types(x)
            if not types or x["lim"] == 1:                       # 不追漲停
                continue
            if H[i] > L[i] and (H[i] - max(O[i], C[i])) / (H[i] - L[i]) >= 0.4:   # 不追長上影線
                continue
            picks.append({"code": code, "name": g["name"].iloc[i], "close": C[i], "types": types, "val": float(x["val"])})
    for _, picks in out.values():
        picks.sort(key=lambda p: -p["val"])                      # 與波段名單相同：成交值大的優先
    return out


def load_index(data_dir):
    x = pd.read_csv(os.path.join(data_dir, "index", "twse.csv"), encoding="utf-8-sig")
    x = x.dropna(subset=["c"]).drop_duplicates("date", keep="last").sort_values("date")
    ma = x["c"].rolling(60).mean()
    return {d: {"close": float(c), "ma60": None if pd.isna(m) else float(m)} for d, c, m in zip(x["date"], x["c"], ma)}


def run(st, days, index):
    for d in sorted(days):
        key = f"{d:%Y-%m-%d}"
        if key not in index:
            print(f"  自動模擬：{key} 沒有加權指數收盤，先停在前一天")
            break
        prev = {k: v for k, v in copy.deepcopy(st).items() if k != "prev"}
        st = step({k: v for k, v in st.items() if k != "prev"}, key, *days[d], index[key])
        st["prev"] = prev
    return st


def summary(st):
    """看對／做對 的統計（網頁直接顯示，不在前端重算）"""
    cfg, tr = st["cfg"], st["trades"]
    done = [p for p in st["picks"] if p.get("done")]
    fin = [p for p in done if p["result"] in ("closed", "missed")]
    grid = {"看對做對": 0, "看對做錯": 0, "看對沒買到": 0, "看錯做對": 0, "看錯做錯": 0, "看錯沒買到": 0}
    for p in fin:
        grid[("看對" if p["right"] else "看錯") +
             ("沒買到" if p["result"] == "missed" else "做對" if p["pl"] > 0 else "做錯")] += 1
    ex = [p["ret"] - p["mkt"] for p in done]
    wins = [t["pl"] for t in tr if t["pl"] > 0]
    loss = [-t["pl"] for t in tr if t["pl"] <= 0]
    part = lambda b: [t for t in tr if t["bull"] is b]  # noqa: E731
    unreal = 0
    for p in st["positions"]:
        amt = p["last"] * p["shares"]
        p["upl"] = round(amt - fee(amt, cfg) - int(amt * 0.003) - p["cost"])
        p["uplp"] = _num(p["upl"] / p["cost"] * 100)
        unreal += p["upl"]
    return {"picks": len(st["picks"]), "judged": len(done), "right": sum(p["right"] for p in done),
            "excess": _num(np.mean(ex)) if ex else None, "grid": grid,
            "trades": len(tr), "wins": len(wins), "pl": sum(t["pl"] for t in tr), "unreal": unreal,
            "avg": _num(np.mean([t["plp"] for t in tr])) if tr else None,
            "pf": _num(sum(wins) / sum(loss)) if sum(loss) else None,
            "missed": sum(p["result"] == "missed" for p in st["picks"]),
            "bull": {"n": len(part(True)), "pl": sum(t["pl"] for t in part(True))},
            "bear": {"n": len(part(False)), "pl": sum(t["pl"] for t in part(False))}}


def save(st, path):
    st["summary"] = summary(st)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, separators=(",", ":"))
    return path


def update_autosim(hist, data_dir, now=None):
    """每日排程呼叫。now：台北時間。隔天 08:30 前重跑可以重算當天（法人資料晚公布），之後買單就定案。"""
    path = os.path.join(data_dir, "autosim.json")
    last = pd.Timestamp(hist["date"].max())
    now = pd.Timestamp(now) if now is not None else pd.Timestamp.now(tz="Asia/Taipei").tz_localize(None)
    st = None
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        if st["date"] == f"{last:%Y-%m-%d}" and now < last + pd.Timedelta(hours=32.5) and st.get("prev"):
            st = st["prev"]                                      # 同一天重跑：從前一天的狀態重算
    if st is None:
        st = new_state()
    st["cfg"] = dict(CFG)                                        # 改規則後從下一個交易日起生效
    # 第一次執行從最新交易日開始；之後補跑漏掉的日子
    after = pd.Timestamp(st["date"]) if st["date"] else last - pd.Timedelta(days=1)
    if last > after:
        st = run(st, build_days(hist, after), load_index(data_dir))
    save(st, path)
    print("【自動模擬】" + st["date"] + " 隔天買單：" +
          ("、".join(f"{o['code']} {o['name']} ≤{o['limit']:g}×{o['shares']}股" for o in st["orders"]) or "無")
          if st["date"] else "【自動模擬】還沒有資料")
    return path


def load_hist():
    from backtest import load_all
    return load_all()


def replay(cfg=None, days=None, index=None):
    here = s.DATA_DIR
    days = days if days is not None else build_days(load_hist())
    index = index or load_index(here)
    first = min(d for d, (_, p) in days.items() if p)
    return run(new_state(dict(CFG, **(cfg or {}))), {d: v for d, v in days.items() if d >= first}, index)


if __name__ == "__main__":
    if "--replay" in sys.argv:
        st = replay()
        st.pop("prev", None)
        print(save(st, os.path.join(s.DATA_DIR, "autosim_replay.json")))
        print(json.dumps(st["summary"], ensure_ascii=False, indent=1))
    else:
        update_autosim(load_hist(), s.DATA_DIR)
