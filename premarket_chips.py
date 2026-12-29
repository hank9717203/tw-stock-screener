# -*- coding: utf-8 -*-
"""
籌碼趨勢（即時看盤頁的柱狀圖）：近 30 個交易日，存在 data/premarket/chips_trend.json
=================================================================================
由 premarket.py 每次執行時呼叫；只補缺的日期，第一次會把 30 天全部回補（約 3 分鐘）。
每列欄位（抓不到就是 null，下次執行會再補）：
  d   日期            c   加權指數收盤
  fx  外資及陸資買賣超（億元，上市，不含外資自營商）
  mg  融資金額增減（億元，上市）      ms  融券餘額增減（千張，上市）   ※ 約 21:30 後才公布
  fl  外資台指期未平倉多單、fs 空單（折合大台口數：大台＋小台÷4＋微台÷20）
  oc  外資臺指選擇權買權未平倉淨額（億元，正＝淨買方）、op 賣權未平倉淨額（億元，正＝淨買方）
"""
import csv
import datetime as dt
import json
import os
import time

import premarket as pm

DAYS = 30   # 圖上顯示、回補的天數
KEEP = 120  # 檔案最多留幾天
OUT = os.path.join(pm.OUT_DIR, "chips_trend.json")
FUTS = (("TXF", "臺股期貨", 1), ("MXF", "小型臺指期貨", 4), ("TMF", "微型臺指期貨", 20))
FIELDS = ("fx", "mg", "ms", "fl", "fs", "oc", "op")


def index_closes(market):
    """{日期: 加權收盤}：data/index/twse.csv，再用這次剛抓到的最近 10 天補上"""
    out = {}
    path = os.path.join(pm.BASE_DIR, "data", "index", "twse.csv")
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                if r.get("c"):
                    out[r["date"][:10]] = float(r["c"])
    for r in ((market or {}).get("twse") or {}).get("recent") or []:
        if r.get("close") is not None:
            out[r["date"]] = r["close"]
    return out


def foreign_net(ds):
    """外資及陸資買賣超（億元）"""
    js = pm.http_get("https://www.twse.com.tw/rwd/zh/fund/BFI82U",
                     {"type": "day", "dayDate": ds.replace("-", ""), "response": "json"}).json()
    f = [pm.norm(x) for x in js.get("fields") or []]
    i = next((k for k, x in enumerate(f) if "差額" in x), 3)
    for r in js.get("data") or []:
        if str(r[0]).strip().startswith("外資及陸資"):
            v = pm.num(r[i])
            return {} if v is None else {"fx": round(v / 1e8, 2)}
    return {}


def margin_change(ds):
    """融資金額增減（億元）、融券增減（千張）＝今日餘額 − 前日餘額"""
    js = pm.http_get("https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN",
                     {"date": ds.replace("-", ""), "selectType": "MS", "response": "json"}).json()
    out = {}
    for t in js.get("tables") or []:
        f = [pm.norm(x) for x in t.get("fields") or []]
        if "前日餘額" not in f or "今日餘額" not in f:
            continue
        ip, it = f.index("前日餘額"), f.index("今日餘額")
        for r in t.get("data") or []:
            name, a, b = str(r[0]), pm.num(r[ip]), pm.num(r[it])
            if not a or not b:  # 還沒公布時會是 0 或空白
                continue
            if name.startswith("融資金額"):      # 仟元
                out["mg"] = round((b - a) / 1e5, 2)
            elif name.startswith("融券"):        # 張
                out["ms"] = round((b - a) / 1e3, 2)
        break
    return out


def chunks(start, end, n=28):
    while start <= end:
        e = min(end, start + dt.timedelta(days=n - 1))
        yield start, e
        start = e + dt.timedelta(days=1)


def futures_oi(start, end):
    """{日期: {fl, fs}}：三種台指期都有資料的日子才算，避免口數忽大忽小"""
    lots = {}
    for code, name, div in FUTS:
        for a, b in chunks(start, end):
            _, rows = pm.taifex_csv("futContractsDateDown", {"commodityId": code}, a, b)
            for r in rows:
                if (pm.pick(r, "商品名稱") or "").strip() != name or pm.ident(pm.pick(r, "身份別", "身分別")) != "foreign":
                    continue
                d = pm.parse_date(pm.pick(r, "日期"))
                x, y = pm.num(pm.pick(r, "多方未平倉口數")), pm.num(pm.pick(r, "空方未平倉口數"))
                if d and x is not None and y is not None:
                    lots.setdefault(d.isoformat(), {})[code] = (x / div, y / div)
    return {d: {"fl": round(sum(v[0] for v in m.values())), "fs": round(sum(v[1] for v in m.values()))}
            for d, m in lots.items() if len(m) == len(FUTS)}


def options_oi(start, end):
    """{日期: {oc, op}}"""
    out = {}
    for a, b in chunks(start, end):
        _, rows = pm.taifex_csv("callsAndPutsDateDown", {"commodityId": "TXO"}, a, b)
        for r in rows:
            if "臺指" not in (pm.pick(r, "商品名稱") or "") or pm.ident(pm.pick(r, "身份別", "身分別")) != "foreign":
                continue
            d = pm.parse_date(pm.pick(r, "日期"))
            side = (pm.pick(r, "買賣權別", "權別") or "").upper()
            v = pm.yi_from_thousand(pm.num(pm.pick(r, "未平倉契約金額買賣淨額", "未平倉買賣差額契約金額")))
            if d and v is not None:
                out.setdefault(d.isoformat(), {})["oc" if "買" in side or "CALL" in side else "op"] = v
    return out


def update(market=None):
    old = {}
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            old = {r["d"]: r for r in json.load(f).get("rows", [])}
    closes = index_closes(market)
    if not closes:
        raise RuntimeError("沒有加權指數收盤資料")
    recent = sorted(closes)[-DAYS:]
    rows = dict(old)
    for d in recent:
        rows[d] = {"d": d, "c": closes[d], **{k: (old.get(d) or {}).get(k) for k in FIELDS}}

    def fill(d, vals):
        if d in rows:
            rows[d].update({k: v for k, v in vals.items() if v is not None})

    for keys, fn in ((("fx",), foreign_net), (("mg", "ms"), margin_change)):
        for d in recent:
            if any(rows[d][k] is None for k in keys):
                try:
                    fill(d, fn(d))
                except Exception as e:  # noqa
                    pm.log(f"  籌碼趨勢 {d} {keys} 失敗：", e)
                time.sleep(2)
    for keys, fn in ((("fl", "fs"), futures_oi), (("oc", "op"), options_oi)):
        miss = [d for d in recent if any(rows[d][k] is None for k in keys)]
        if miss:
            try:
                for d, v in fn(dt.date.fromisoformat(miss[0]), dt.date.fromisoformat(miss[-1])).items():
                    fill(d, v)
            except Exception as e:  # noqa
                pm.log(f"  籌碼趨勢 {keys} 失敗：", e)
    out = [rows[d] for d in sorted(rows)][-KEEP:]
    os.makedirs(pm.OUT_DIR, exist_ok=True)
    body = ",\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in out)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(f'{{"updated":"{dt.datetime.now():%Y-%m-%d %H:%M}","rows":[\n{body}\n]}}\n')
    lack = {k: sum(rows[d][k] is None for d in recent) for k in FIELDS}
    pm.log(f"  籌碼趨勢 {recent[0]}～{recent[-1]}，缺資料天數：", {k: v for k, v in lack.items() if v} or "無")


if __name__ == "__main__":
    update()
