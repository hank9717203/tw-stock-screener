# -*- coding: utf-8 -*-
"""
把 data/premarket/latest.json 寫成盤前分析，輸出 data/premarket/report.json（即時看盤頁上方顯示）
==========================================================================================
* 用法：python premarket_report.py [--print] [--rule]
        python premarket_report.py --merge 規則版report.json claude.json 輸出.json（每天早上由 Claude 撰寫後合併）
* 有設定 ANTHROPIC_API_KEY（GitHub → Settings → Secrets → Actions）就用 Claude 以資深分析師口吻撰寫
* 沒有金鑰或 Claude 失敗，就用下面的規則自動產生（免費）
report.json：{"date", "session_date", "generated_at", "by": "claude"|"rule", "bias", "headline",
              "sections": [{"h": 標題, "p": [段落...]}], "levels": {...}, "disclaimer"}
"""
import datetime as dt
import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
P_DIR = os.path.join(BASE_DIR, "data", "premarket")
DISCLAIMER = "以上為公開資料整理與個人觀點，僅供參考，不構成投資建議；進出場請自行判斷並控制風險。"


def f(x, nd=0, sign=False):
    """數字格式：千分位、小數位、正號"""
    if x is None:
        return "—"
    s = f"{x:,.{nd}f}"
    return ("+" + s) if sign and x > 0 else s


def bs(x, unit="億"):
    """買超／賣超文字"""
    if x is None:
        return "—"
    return f"買超 {f(abs(x), 2)} {unit}" if x >= 0 else f"賣超 {f(abs(x), 2)} {unit}"


def g(d, *ks):
    for k in ks:
        if d is None:
            return None
        d = d.get(k) if isinstance(d, dict) else None
    return d


WHO = (("foreign", "外資"), ("dealer", "自營商"), ("trust", "投信"))


def _k(r, key):
    """千元；舊資料只有億元時換算"""
    if r is None:
        return None
    if r.get(key + "_k") is not None:
        return r[key + "_k"]
    v = r.get(key + "_yi")
    return None if v is None else round(v * 1e5)


def opt_signal(op):
    """每個身份別的多空力道：買權淨額 − 賣權淨額（未平倉、當日交易），較前日變化與收斂／擴大"""
    if not op or not op.get("latest"):
        return None
    L, P = op["latest"], op.get("prev") or {}
    out = {}
    for who, name in WHO:
        c, p = g(L, "call", who), g(L, "put", who)
        if not c or not p:
            continue
        c, p = dict(c), dict(p)
        for r, cp in ((c, "call"), (p, "put")):
            for k in ("net_amt", "oi_net_amt"):
                r[k + "_k"] = _k(r, k)
            pr = g(P, cp, who)
            if pr and r.get("oi_net_amt_k") is not None and _k(pr, "oi_net_amt") is not None:
                r["oi_net_amt_k_chg"] = r["oi_net_amt_k"] - _k(pr, "oi_net_amt")
            if pr and r.get("oi_net_lots") is not None and pr.get("oi_net_lots") is not None:
                r["oi_net_lots_chg"] = r["oi_net_lots"] - pr["oi_net_lots"]
        x = {"call": c, "put": p,
             "trade_force_k": (c.get("net_amt_k") or 0) - (p.get("net_amt_k") or 0),
             "oi_force_k": (c.get("oi_net_amt_k") or 0) - (p.get("oi_net_amt_k") or 0),
             "oi_force_lots": (c.get("oi_net_lots") or 0) - (p.get("oi_net_lots") or 0)}
        if c.get("oi_net_amt_k_chg") is not None and p.get("oi_net_amt_k_chg") is not None:
            x["oi_force_chg_k"] = c["oi_net_amt_k_chg"] - p["oi_net_amt_k_chg"]
        pc, pp = g(P, "call", who), g(P, "put", who)
        if pc and pp and None not in (pc.get("oi_net_lots"), pp.get("oi_net_lots")):
            now = abs(c.get("oi_net_lots") or 0) + abs(p.get("oi_net_lots") or 0)
            before = abs(pc["oi_net_lots"]) + abs(pp["oi_net_lots"])
            x["gross_lots"], x["gross_lots_prev"] = now, before
            x["converge"] = "收斂" if now < before * 0.95 else "擴大" if now > before * 1.05 else "持平"
        # 判讀
        fk = x["oi_force_k"]
        dirn = "偏多" if fk > 50000 else "偏空" if fk < -50000 else "中性"
        ca, pa = c.get("oi_net_amt_k") or 0, p.get("oi_net_amt_k") or 0
        if ca > 0 and pa > 0:
            shape = "買權、賣權都淨買（押波動）"
        elif ca < 0 and pa < 0:
            shape = "買權、賣權都淨賣（賺時間價值、看盤整）"
        elif ca >= 0 >= pa:
            shape = "買買權、賣賣權（多方結構）"
        else:
            shape = "賣買權、買賣權（空方結構）"
        t = f"未平倉多空力道 {f(fk, 0, True)} 千元，{dirn}；{shape}"
        if x.get("oi_force_chg_k") is not None:
            ch = x["oi_force_chg_k"]
            t += f"；較前日 {f(ch, 0, True)}，" + ("往多方加碼" if ch > 50000 else "往空方調整" if ch < -50000 else "變化不大")
        tf = x["trade_force_k"]
        t += f"；今日交易力道 {f(tf, 0, True)}（{'買多' if tf > 0 else '偏空' if tf < 0 else '持平'}）"
        if x.get("converge"):
            t += f"；淨部位 {f(x['gross_lots_prev'])} → {f(x['gross_lots'])} 口，{x['converge']}"
        x["direction"], x["shape"], x["text"] = dirn, shape, t + "。"
        out[who] = x
    return out


def opt_hist(op):
    """近 5 日各身份別：買權、賣權未平倉淨額（千元）與多空力道"""
    rows = []
    for d, day in sorted((op or {}).get("history", {}).items()):
        row = {"date": d}
        for who, _ in WHO:
            c, p = g(day, "call", who), g(day, "put", who)
            if c and p:
                ck, pk = _k(c, "oi_net_amt"), _k(p, "oi_net_amt")
                row[who] = {"call_k": ck, "put_k": pk,
                            "force_k": None if ck is None or pk is None else ck - pk,
                            "call_lots": c.get("oi_net_lots"), "put_lots": p.get("oi_net_lots")}
        rows.append(row)
    return rows


DT_RULES_TEXT = [
    "進場規則一（看平盤）：開盤後 5 分鐘站穩平盤（昨收）之上才考慮；開在平盤下、或跌破平盤的就放棄。",
    "進場規則二（防隔日沖、開高走低）：開盤漲超過 3% 不追；等 9:15～9:30 隔日沖的賣壓倒完，"
    "拉回不破平盤或開盤價、出現第一根帶量紅 K 再進場。",
    "出場：停損放在開盤價或當天低點下方，跌破就走；10:00 前還沒發動、或拉高後量縮跌回進場價，也先出場；當天一定平倉。",
]


def tick(p):
    """台股升降單位"""
    return 0.01 if p < 10 else 0.05 if p < 50 else 0.1 if p < 100 else 0.5 if p < 500 else 1 if p < 1000 else 5


def tround(p, up=False):
    import math
    t = tick(p)
    n = p / t
    return round((math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)) * t, 2)


def order_plan(r):
    """掛單計畫：突破昨高觸價進一半、回測突破點加碼、停損、目標（皆不超過漲停）"""
    c, h, l = r["close"], r.get("high") or r["close"], r.get("low") or r["close"]
    limit_up = tround(c * 1.1)
    trig = tround(h + tick(h) * 0.5, up=True)
    if trig <= h:
        trig = round(h + tick(h), 2)
    # 昨天收在高點附近才用「突破昨高」；收離高點太遠（>3%）就改用平盤上 3% 內的價位
    trig = min(max(trig, tround(c * 1.005, up=True)), tround(c * 1.03), limit_up)
    add = tround(max(c, trig * 0.985))
    stop = tround(max(c * 0.98, min(l, add * 0.98)) if l < c else c * 0.98)
    stop = min(stop, tround(add - tick(add)))
    res = [x for x in (r.get("resistance") or []) if x > trig * 1.01]
    tgt = res[0] if res else tround(trig * 1.04)
    tgt = min(tgt, limit_up)
    return {"trigger": trig, "add": add, "stop": stop, "target": tgt, "limit_up": limit_up,
            "skip_if_open_above": tround(c * 1.03),
            "risk_pct": round((trig - stop) / trig * 100, 1), "reward_pct": round((tgt - trig) / trig * 100, 1)}


def pick_daytrade(D, k=5):
    """從選股程式的當沖候選挑 k 檔：外資買超的優先，再依成交值"""
    dtj = D.get("daytrade") or {}
    rows = dtj.get("rows") or []
    if not rows or (D.get("session_date") and dtj.get("date") != D.get("session_date")):
        return dtj, []
    # 推薦順序：沒有漲停（隔日沖賣壓小）、外資買超、成交值大
    rows = sorted(rows, key=lambda r: (1 if r.get("limit_up") else 0,
                                       -(1 if (r.get("foreign_lots") or 0) > 0 else 0), -(r.get("value_yi") or 0)))
    out = []
    for r in rows[:k]:
        c = r["close"]
        stops = [x for x in (r.get("low"), r.get("ma5")) if x and x < c]
        r = dict(r, stop=max(stops) if stops else None)
        r["plan"] = order_plan(r)
        out.append(r)
    return dtj, out


def daytrade_section(D):
    dtj, picks = pick_daytrade(D)
    if not picks:
        return None
    p = [f"依選股程式「當沖候選」條件（{dtj.get('rule')}），{dtj['date']} 共 {dtj.get('count')} 檔符合，"
         f"挑外資買超、成交值大的 {len(picks)} 檔："]
    for i, r in enumerate(picks):
        if i < 2:
            o = r["plan"]
            p.append(f"★推薦{i + 1} {r['code']} {r['name']}（昨收 {f(r['close'], 2)}）掛單："
                     f"觸價 {f(o['trigger'], 2)} 突破昨高先進一半；回測 {f(o['add'], 2)} 守住加碼另一半；"
                     f"停損 {f(o['stop'], 2)}；目標 {f(o['target'], 2)}（風險 {o['risk_pct']}%／報酬 {o['reward_pct']}%）。"
                     f"開盤就高於 {f(o['skip_if_open_above'], 2)}（漲超過 3%）時取消觸價單、不追。")
        p.append(f"{r['code']} {r['name']}：昨收 {f(r['close'], 2)}（{f(r.get('chg_pct'), 2, True)}%"
                 + ("、漲停" if r.get("limit_up") else "") + f"），成交值 {f(r.get('value_yi'), 1)} 億、量為 20 日均量 "
                 f"{f(r.get('vol_vs_20d'), 1)} 倍，外資 {f(r.get('foreign_lots'), 0, True)} 張；"
                 + (f"停損參考 {f(r['stop'], 2)}（昨低／5 日線）" if r.get("stop") else "停損參考 昨收下方 2%")
                 + (f"，上方壓力 {f(r['resistance'][0], 2)}" if r.get("resistance") else "")
                 + ("；昨天漲停／大漲，隔日沖賣壓風險高，開高更不追" if r.get("limit_up") or (r.get("chg_pct") or 0) >= 7 else "")
                 + "。")
    p.extend(DT_RULES_TEXT)
    p.append("大盤偏空時當沖成功率較低，部位要比平常小。")
    return {"h": "七、今日當沖觀察名單", "p": p}


# ----------------------------------------------------------------------------
# 波段名單（打底完成 或 低檔爆量）＋追蹤清單
# ----------------------------------------------------------------------------
SWING_RULES_TEXT = [
    "買法：到了「等的價位」先不買，等一天；隔天收盤沒有再跌破前一天的低點，才買進。",
    "部位：加權指數站回月線之前，最多先買 1 檔、約 5 萬元（零股）；同一個題材只選 1 檔；總共最多 2 檔。",
    "出場：收盤跌破停損價就賣；買進後約 20 個交易日還沒漲，也先出場。",
    "優先看「打底完成」；「低檔爆量」回測表現較差，先只觀察、不用真錢買。",
]
SWING_NOTE = ("回測（2026/7～12，扣掉同期全市場平均）：打底完成訊號 20 日後平均多 1.3 個百分點、勝率約 47%；"
              "低檔爆量 20 日後平均少 4.0 個百分點、勝率約 38%，樣本少且期間短，價位沒有證明會賺，只當觀察名單。")


def _lv(xs, n=3):
    return [x[0] if isinstance(x, (list, tuple)) else x for x in (xs or [])][:n]


def swing_plan(r):
    """新名單的等待價位與停損：低檔爆量＝回到爆量 K 的下半部；打底完成＝拉回月線附近"""
    k = (r.get("k3") or [{}])[-1]
    c = r["close"]
    if "低檔爆量" in (r.get("types") or []) and k.get("low"):
        lo, hi = k["low"], (k["high"] + k["low"]) / 2
        stop = k["low"] * 0.97
        why = "回到爆量那根 K 棒的下半部（不破當天低點）"
    else:
        ma20 = r.get("ma20") or c
        lo, hi = ma20, min(c, ma20 * 1.03)
        stop = min(r.get("low10") or ma20, ma20 * 0.95)
        why = "拉回月線附近"
    lo, hi = tround(min(lo, hi)), tround(max(lo, hi), up=True)
    return {"zone": [lo, hi], "stop": tround(min(stop, lo * 0.98)), "why": why}


def swing_status(w, r):
    """追蹤股的今天狀態。w：追蹤清單一列（zone、stop）；r：swing.json 的最新 K 線"""
    if not r or r.get("missing") or not r.get("k3"):
        return {"state": "nodata", "text": "還沒有最新收盤資料（下一個交易日收盤後才會更新）"}
    lo, hi = w["zone"]
    stop = w["stop"]
    k = r["k3"]
    t = k[-1]
    pv = k[-2] if len(k) >= 2 else None
    c = t["close"]
    if c < stop:
        return {"state": "stopped", "text": f"收盤 {f(c, 2)} 跌破停損 {f(stop, 2)}，出場／移出名單"}
    added = w.get("added") or ""
    # 只算加入名單「之後」的到價（加入當天的 K 棒是訂價位時已經看到的）
    if pv and pv["date"] > added and pv["low"] <= hi and c >= pv["low"]:
        return {"state": "buy", "text": f"買進條件成立：前一天到價（低點 {f(pv['low'], 2)}），今天收盤 {f(c, 2)} 沒有跌破，"
                                       f"可以照部位規則買進，停損 {f(stop, 2)}"}
    if t["date"] > added and t["low"] <= hi:
        return {"state": "touched", "text": f"今天到價（低點 {f(t['low'], 2)}，收盤 {f(c, 2)}），先不買；"
                                           f"下一個交易日收盤沒跌破 {f(t['low'], 2)} 才買"}
    return {"state": "waiting", "text": f"還沒到價：收盤 {f(c, 2)}，離等的價位上緣 {f(hi, 2)} 還有 {f((c / hi - 1) * 100, 1)}%"}


def pick_swing(D, n=5):
    """回傳 (新名單 n 檔含價位, 追蹤清單含狀態)；swing.json 日期要等於最新收盤日"""
    sj = D.get("swing") or {}
    fresh = sj.get("date") and sj.get("date") == D.get("session_date")
    new = []
    if fresh:
        watched = {str(w.get("code")) for w in (D.get("swing_watch") or {}).get("rows", [])}
        for r in (sj.get("rows") or []):
            if r["code"] in watched:
                continue
            new.append(dict(r, plan=swing_plan(r)))
            if len(new) >= n:
                break
    latest = {r.get("code"): r for r in (sj.get("watch") or [])} if fresh else {}
    watch = []
    for w in (D.get("swing_watch") or {}).get("rows", []):
        r = latest.get(str(w["code"]))
        watch.append(dict(w, latest=r, status=swing_status(w, r)))
    return sj, new, watch


def update_watch(D, today, max_rows=12, max_days=28):
    """新的追蹤清單：移除跌破停損、加入超過 max_days 天還沒買的；新名單補進來（總數上限 max_rows）"""
    sj, new, watch = pick_swing(D)
    keep = []
    for w in watch:
        st = w["status"]["state"]
        age = (dt.date.fromisoformat(today) - dt.date.fromisoformat(w.get("added", today))).days
        if st == "stopped" or (age > max_days and st in ("waiting", "nodata")):
            continue
        keep.append({k: v for k, v in w.items() if k not in ("latest", "status")})
    for r in new:
        if len(keep) >= max_rows:
            break
        keep.append({"code": r["code"], "name": r["name"], "zone": r["plan"]["zone"], "stop": r["plan"]["stop"],
                     "added": today, "src": "、".join(r.get("types") or []) + f"（{sj.get('date')}）"})
    return {"updated": today, "note": "波段追蹤清單：zone 等的價位、stop 收盤跌破就停損。由每日盤前分析維護。", "rows": keep}


def _sr_text(r):
    s, res = _lv(r.get("support")), _lv(r.get("resistance"))
    return (f"支撐 {'、'.join(f(x, 2) for x in s) if s else '近期沒有明顯支撐（用停損控制）'}；"
            f"壓力 {'、'.join(f(x, 2) for x in res) if res else '上方沒有明顯壓力'}")


def swing_section(D):
    sj, new, watch = pick_swing(D)
    if not sj and not watch:
        return None
    tw = g(D, "market", "twse") or {}
    p = [f"選股條件（符合任一種）：①打底完成：{'、'.join((sj.get('rules') or {}).get('打底完成', [])) or '跌深後量縮打底、長紅站回月線'}；"
         f"②低檔爆量：{'、'.join((sj.get('rules') or {}).get('低檔爆量', [])) or '跌深、在 60 日低點附近爆量收紅'}。"]
    if tw.get("ma20"):
        above = tw["close"] >= tw["ma20"]
        p.append(f"加權指數收 {f(tw['close'], 0)}，{'在' if above else '還在'}月線 {f(tw['ma20'], 0)} {'之上' if above else '之下'}，"
                 + ("最多買 2 檔。" if above else "最多先買 1 檔、約 5 萬元。"))
    if sj.get("date") != D.get("session_date"):
        p.append("今天沒有最新的波段名單（選股程式還沒跑完）。")
    elif not new:
        p.append(f"{sj['date']} 沒有新的股票符合條件。")
    else:
        p.append(f"新名單（{sj['date']} 共 {sj.get('count')} 檔符合，依成交值列前 {len(new)} 檔）：")
        for r in new:
            o = r["plan"]
            lv_only = "打底完成" not in (r.get("types") or [])
            p.append(f"{r['code']} {r['name']}【{'、'.join(r.get('types') or [])}】" + ("（只觀察，先不用真錢買）" if lv_only else "") + f"收盤 {f(r['close'], 2)}（{f(r.get('chg_pct'), 2, True)}%），"
                     f"成交值 {f(r.get('value_yi'), 1)} 億、量為 20 日均量 {f(r.get('vol_vs_20d'), 1)} 倍，"
                     f"外資近 5 日 {f(r.get('foreign_5d_lots'), 0, True)} 張、投信近 5 日 {f(r.get('trust_5d_lots'), 0, True)} 張；"
                     f"{_sr_text(r)}。等的價位 {f(o['zone'][0], 2)}～{f(o['zone'][1], 2)}（{o['why']}），收盤跌破 {f(o['stop'], 2)} 停損。")
    if watch:
        p.append("追蹤中：")
        for w in watch:
            r = w.get("latest") or {}
            obs = "（只觀察，先不用真錢買）" if str(w.get("src", "")).startswith("低檔爆量") else ""
            p.append(f"{w['code']} {w.get('name', '')}{obs}（等 {f(w['zone'][0], 2)}～{f(w['zone'][1], 2)}，停損 {f(w['stop'], 2)}）："
                     f"{w['status']['text']}" + (f"；{_sr_text(r)}" if r.get("close") else "") + "。")
    p.extend(SWING_RULES_TEXT)
    p.append(SWING_NOTE)
    return {"h": "八、波段觀察名單", "p": p}


# ----------------------------------------------------------------------------
# 規則版
# ----------------------------------------------------------------------------
def rule_report(D):
    score = 0
    notes = []  # (分數, 原因) 用在結論
    sec = []

    # 1. 大盤與量能 ---------------------------------------------------------
    tw, ot = g(D, "market", "twse"), g(D, "market", "tpex")
    p = []
    if tw:
        c, ma5, ma20 = tw["close"], tw.get("ma5"), tw.get("ma20")
        line = (f"加權指數收 {f(c, 2)} 點，{'上漲' if (tw.get('change') or 0) >= 0 else '下跌'} "
                f"{f(abs(tw.get('change') or 0), 2)} 點（{f(tw.get('change_pct'), 2, True)}%）")
        if tw.get("value_yi"):
            line += f"，成交金額 {f(tw['value_yi'], 0)} 億元"
            if tw.get("value_avg5_yi"):
                r = tw["value_yi"] / tw["value_avg5_yi"]
                line += (f"，較前 5 日均量{'放大' if r >= 1 else '萎縮'} {abs(r - 1) * 100:.0f}%")
        p.append(line + "。")
        pos = []
        if ma5:
            pos.append(f"5 日均線 {f(ma5, 0)}（{'站上' if c >= ma5 else '跌破'}）")
            score += 1 if c >= ma5 else -1
        if ma20:
            pos.append(f"20 日均線 {f(ma20, 0)}（{'站上' if c >= ma20 else '跌破'}）")
            score += 1 if c >= ma20 else -1
            notes.append((1 if c >= ma20 else -1, "指數在月線之上" if c >= ma20 else "指數跌破月線"))
        if pos:
            p.append("技術面：" + "、".join(pos) + f"；近 20 日區間 {f(tw.get('low20'), 0)}～{f(tw.get('high20'), 0)}。")
        chg = tw.get("change") or 0
        vr = (tw["value_yi"] / tw["value_avg5_yi"]) if tw.get("value_yi") and tw.get("value_avg5_yi") else 1
        if chg > 0 and vr >= 1.1:
            p.append("價漲量增，買盤追價意願明確，屬健康的攻擊型態。")
        elif chg > 0 and vr < 0.9:
            p.append("價漲量縮，上漲靠惜售而非追價，續航力需要量能確認。")
        elif chg < 0 and vr >= 1.1:
            p.append("價跌量增，代表有籌碼在高檔出脫，短線要提防賣壓延續。")
        elif chg < 0 and vr < 0.9:
            p.append("價跌量縮，屬於量縮整理，賣壓並不沉重。")
    if ot:
        p.append(f"櫃買指數收 {f(ot['close'], 2)} 點（{f(ot.get('change_pct'), 2, True)}%），"
                 f"成交 {f(ot.get('value_yi'), 0)} 億元；"
                 + ("中小型股表現強於大盤，市場風險胃納偏高。" if tw and (ot.get("change_pct") or 0) > (tw.get("change_pct") or 0)
                    else "中小型股相對弱於大盤，資金集中在權值股。"))
    if p:
        sec.append({"h": "一、大盤與成交量", "p": p})

    # 2. 三大法人現貨 -------------------------------------------------------
    ins = D.get("insti")
    if ins:
        rows = {r["name"]: r for r in ins["rows"]}
        def find(*keys):
            for n, r in rows.items():
                if all(k in n for k in keys):
                    return r
            return None
        fx = find("外資及陸資") or find("外資")
        tr = find("投信")
        dl_self, dl_hedge = find("自營商", "自行"), find("自營商", "避險")
        tot = find("合計")
        dl = None
        if dl_self or dl_hedge:
            dl = round((g(dl_self, "net_yi") or 0) + (g(dl_hedge, "net_yi") or 0), 2)
        p = [f"{ins['date']} 三大法人合計{bs(g(tot, 'net_yi'))}：外資{bs(g(fx, 'net_yi'))}、"
             f"投信{bs(g(tr, 'net_yi'))}、自營商{bs(dl)}。"]
        fxn = g(fx, "net_yi") or 0
        if abs(fxn) >= 100:
            p.append(f"外資單日{'大買' if fxn > 0 else '大賣'}超過百億，是左右指數方向的主力，" +
                     ("回補力道可望延續。" if fxn > 0 else "提款壓力不容忽視。"))
        elif fxn:
            p.append("外資買賣超規模不大，屬於調節性質，方向感有限。")
        trn = g(tr, "net_yi") or 0
        if trn > 10:
            p.append("投信持續加碼，內資作帳/布局動能有利中小型與題材股。")
        elif trn < -10:
            p.append("投信調節，留意投信重押的中小型股短線壓力。")
        score += 1 if fxn > 30 else (-1 if fxn < -30 else 0)
        if abs(fxn) > 30:
            notes.append((1 if fxn > 0 else -1, "外資現貨買超" if fxn > 0 else "外資現貨賣超"))
        sec.append({"h": "二、三大法人買賣超（上市）", "p": p})

    # 3. 期貨未平倉 ---------------------------------------------------------
    tx = g(D, "fut", "TXF")
    if tx:
        fo = g(tx, "latest", "foreign") or {}
        p = []
        n, c = fo.get("oi_net_lots"), fo.get("oi_net_lots_chg")
        if n is not None:
            p.append(f"外資台指期未平倉淨{'多單' if n >= 0 else '空單'} {f(abs(n))} 口"
                     + (f"，較前一日{'增加多單/減少空單' if c > 0 else '增加空單/減少多單'} {f(abs(c))} 口" if c else "")
                     + f"（未平倉契約金額淨額 {f(fo.get('oi_net_amt_yi'), 1, True)} 億元）。")
            if n < -30000:
                p.append("外資期貨空單部位偏重，現貨部位的避險需求高，指數上檔容易遇到壓力。")
            elif n > 10000:
                p.append("外資期貨站在多方，對後市看法偏正向。")
            if c:
                score += 1 if c > 1500 else (-1 if c < -1500 else 0)
                if abs(c) > 1500:
                    notes.append((1 if c > 0 else -1, "外資期貨偏多加碼" if c > 0 else "外資期貨空單加碼"))
        for who in ("trust", "dealer"):
            r = g(tx, "latest", who)
            if r and r.get("oi_net_lots") is not None:
                p.append(f"{'投信' if who == 'trust' else '自營商'}未平倉淨額 {f(r['oi_net_lots'], 0, True)} 口"
                         + (f"（{f(r.get('oi_net_lots_chg'), 0, True)}）" if r.get("oi_net_lots_chg") else "") + "。")
        if p:
            sec.append({"h": "三、台指期三大法人未平倉", "p": p})

    # 4. 選擇權：重點看「交易買賣差額」與「未平倉買賣差額」（買權、賣權 × 三大法人）與較前日變化 ----
    op = D.get("opt")
    sig = opt_signal(op)
    if sig:
        p = [f"{op['date']} 臺指選擇權三大法人（金額單位：千元，與期交所網站相同）。"
             "看法：買權淨額越大、賣權淨額越小＝偏多；未平倉淨額較前日往哪邊變＝方向；淨部位變小＝收斂。"]
        for who, name in WHO:
            x = sig.get(who)
            if not x:
                continue
            c, pt = x["call"], x["put"]
            line = (f"{name}：買權 交易差額 {f(c.get('net_lots'), 0, True)} 口／{f(c.get('net_amt_k'), 0, True)}、"
                    f"未平倉差額 {f(c.get('oi_net_lots'), 0, True)} 口／{f(c.get('oi_net_amt_k'), 0, True)}"
                    + (f"（較前日 {f(c.get('oi_net_lots_chg'), 0, True)} 口／{f(c.get('oi_net_amt_k_chg'), 0, True)}）" if c.get("oi_net_amt_k_chg") is not None else "")
                    + f"；賣權 交易差額 {f(pt.get('net_lots'), 0, True)} 口／{f(pt.get('net_amt_k'), 0, True)}、"
                    f"未平倉差額 {f(pt.get('oi_net_lots'), 0, True)} 口／{f(pt.get('oi_net_amt_k'), 0, True)}"
                    + (f"（較前日 {f(pt.get('oi_net_lots_chg'), 0, True)} 口／{f(pt.get('oi_net_amt_k_chg'), 0, True)}）" if pt.get("oi_net_amt_k_chg") is not None else "")
                    + f"。→ {x['text']}")
            p.append(line)
        fx = sig.get("foreign")
        if fx:
            s_ = (1 if fx["oi_force_k"] > 0 else -1) if abs(fx["oi_force_k"]) >= 100000 else 0
            if fx.get("oi_force_chg_k") is not None and abs(fx["oi_force_chg_k"]) >= 100000:
                s_ += 1 if fx["oi_force_chg_k"] > 0 else -1
            score += max(-2, min(2, s_))
            if s_:
                notes.append((1 if s_ > 0 else -1, "外資選擇權偏多" if s_ > 0 else "外資選擇權偏空"))
        sec.append({"h": "四、選擇權方向（三大法人買賣權差額）", "p": p})

    pcr = g(D, "pcr", "latest")
    if pcr:
        r = pcr.get("oi_ratio_pct")
        txt = (f"Put/Call 未平倉比 {f(r, 2)}%、成交量比 {f(pcr.get('vol_ratio_pct'), 2)}%。")
        if r is not None:
            txt += ("賣權未平倉明顯多於買權，代表賣方（多為法人）願意在下方提供支撐，籌碼結構偏多。" if r >= 120 else
                    "買權未平倉偏多，上方壓力相對沉重，籌碼結構偏保守。" if r <= 90 else
                    "比值落在中性區間，多空籌碼大致均衡。")
        sec[-1]["p"].append(txt) if sec and sec[-1]["h"].startswith("四") else sec.append({"h": "四、選擇權籌碼", "p": [txt]})

    # 5. 夜盤與美股 ---------------------------------------------------------
    p = []
    night, day = g(D, "tx", "night"), g(D, "tx", "day")
    if night and day and night["date"] > day["date"]:
        d = night["close"] - day["close"]
        p.append(f"台指期夜盤收 {f(night['close'])}，較日盤收盤 {f(day['close'])} {f(d, 0, True)} 點"
                 f"（{d / day['close'] * 100:+.2f}%），" +
                 ("預告今天開高。" if d > 30 else "預告今天開低。" if d < -30 else "開盤預期平穩。"))
        pct = d / day["close"] * 100
        score += 1 if pct > 0.3 else (-1 if pct < -0.3 else 0)
        if abs(pct) > 0.3:
            notes.append((1 if pct > 0 else -1, "夜盤上漲" if pct > 0 else "夜盤下跌"))
    us = {x["symbol"]: x for x in (D.get("us") or [])}
    if us:
        parts = [f"{x['name']} {f(x['close'], 2)}（{f(x['change_pct'], 2, True)}%）" for x in us.values()]
        p.append("隔夜國際市場：" + "、".join(parts) + "。")
        for sym, th in (("^SOX", 1.0), ("TSM", 1.0)):
            x = us.get(sym)
            if x:
                score += 1 if x["change_pct"] > th else (-1 if x["change_pct"] < -th else 0)
                if abs(x["change_pct"]) > th:
                    notes.append((1 if x["change_pct"] > 0 else -1, f"{x['name']}{'走強' if x['change_pct'] > 0 else '走弱'}"))
    if p:
        sec.append({"h": "五、夜盤與隔夜美股", "p": p})

    # 7.（放在結論後）當沖觀察名單 ----
    dt_sec = daytrade_section(D)

    # 6. 結論 --------------------------------------------------------------
    bias = "偏多" if score >= 3 else "偏空" if score <= -3 else "區間震盪"
    pros = [n for s, n in notes if s > 0]
    cons = [n for s, n in notes if s < 0]
    levels = {}
    p = []
    if tw:
        sup = sorted(x for x in (tw.get("ma5"), tw.get("ma20"), tw.get("low20")) if x and x < tw["close"])
        res = sorted(x for x in (tw.get("ma5"), tw.get("ma20"), tw.get("high20")) if x and x > tw["close"])
        if sup:
            levels["support"] = round(sup[-1])
        if res:
            levels["resistance"] = round(res[0])
    p.append(f"綜合評分 {score:+d}，今日盤勢看法：{bias}。"
             + (f"有利因素：{'、'.join(pros)}。" if pros else "")
             + (f"不利因素：{'、'.join(cons)}。" if cons else ""))
    if levels:
        p.append("加權指數觀察："
                 + (f"下檔支撐 {f(levels['support'])}" if "support" in levels else "")
                 + ("；" if len(levels) == 2 else "")
                 + (f"上檔壓力 {f(levels['resistance'])}" if "resistance" in levels else "") + "。")
    p.append({"偏多": "策略上逢回偏多操作，優先關注法人同步買超、量價配合的強勢股；跌破支撐則降低持股。",
              "偏空": "策略上保守為宜，反彈減碼、不追高，持股控制在可承受範圍；站回壓力之上再重新評估。",
              "區間震盪": "多空訊號分歧，宜區間操作：靠近支撐分批布局、接近壓力適度獲利了結，避免重押單一方向。"}[bias])
    sec.append({"h": "六、今日展望與操作策略", "p": p})
    if dt_sec:
        sec.append(dt_sec)
    sw_sec = swing_section(D)
    if sw_sec:
        sec.append(sw_sec)

    head = f"盤勢{bias}"
    if tw:
        head = (f"加權 {f(tw['close'], 0)}（{f(tw.get('change_pct'), 2, True)}%），"
                f"外資{bs(g(D, 'insti') and next((r['net_yi'] for r in D['insti']['rows'] if '外資及陸資' in r['name']), None))}，"
                f"今日看法：{bias}")
    return {"bias": bias, "score": score, "headline": head, "sections": sec, "levels": levels}


# ----------------------------------------------------------------------------
# Claude 版（有 ANTHROPIC_API_KEY 才用）
# ----------------------------------------------------------------------------
SYSTEM = """你是一位在華爾街有二十年經驗的資深台股策略分析師，每天開盤前為一般投資人撰寫盤前分析。
用繁體中文、專業但白話的口吻（看得懂的程度：剛入門的投資人）。只根據提供的數據，不要捏造任何數字或新聞。
內容必須涵蓋：
1. 大盤（加權、櫃買）收盤、漲跌與成交量（和前 5 日均量比較），以及均線位置
2. 證交所三大法人買賣超（外資、投信、自營商）與意義
3. 台指期三大法人未平倉（特別是外資淨空/淨多與增減）
4. 期交所選擇權買賣權分計三大法人：交易口數與契約金額、未平倉口數與契約金額（買權、賣權分開），並解讀外資部位是偏多、偏空或押波動；搭配 Put/Call ratio
5. 夜盤與隔夜美股（有資料才寫）
6. 今日展望：多空看法（偏多/區間震盪/偏空擇一）、加權指數支撐與壓力、操作策略
數字請保留原單位（億元、口、點）。每段 2～5 句，避免空話。"""

SCHEMA = {
    "type": "object",
    "properties": {
        "bias": {"type": "string", "enum": ["偏多", "區間震盪", "偏空"]},
        "headline": {"type": "string", "description": "一句話重點，40 字以內"},
        "sections": {"type": "array", "items": {
            "type": "object",
            "properties": {"h": {"type": "string"}, "p": {"type": "array", "items": {"type": "string"}}},
            "required": ["h", "p"], "additionalProperties": False}},
        "support": {"type": "number"},
        "resistance": {"type": "number"},
    },
    "required": ["bias", "headline", "sections", "support", "resistance"],
    "additionalProperties": False,
}


def claude_report(D, rule):
    import anthropic
    client = anthropic.Anthropic()
    data = {k: D.get(k) for k in ("calendar", "market", "insti", "opt", "fut", "pcr", "tx", "us")}
    msg = ("以下是最新的公開市場數據（JSON）。另附程式依規則算出的參考評分，你可以不同意。\n\n"
           f"<data>\n{json.dumps(data, ensure_ascii=False)}\n</data>\n\n"
           f"<rule_based>\n{json.dumps({'bias': rule['bias'], 'score': rule['score'], 'levels': rule['levels']}, ensure_ascii=False)}\n</rule_based>\n\n"
           "請撰寫今天的盤前分析。")
    resp = client.beta.messages.create(
        model=os.environ.get("CLAUDE_MODEL", "claude-opus-5-5"),
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
        system=SYSTEM,
        messages=[{"role": "user", "content": msg}],
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude 拒絕回應")
    text = next(b.text for b in resp.content if b.type == "text")
    js = json.loads(text)
    print("  Claude 用量：", resp.usage.input_tokens, "/", resp.usage.output_tokens, "tokens")
    return {"bias": js["bias"], "score": rule["score"], "headline": js["headline"], "sections": js["sections"],
            "levels": {"support": round(js["support"]), "resistance": round(js["resistance"])}}


def merge(rule_path, claude_path, out_path):
    """把 Claude 寫的 {bias, headline, sections, support, resistance} 合併進規則版 report.json（保留表格與日期）"""
    with open(rule_path, encoding="utf-8") as fh:
        base = json.load(fh)
    with open(claude_path, encoding="utf-8") as fh:
        c = json.load(fh)
    assert c.get("bias") in ("偏多", "區間震盪", "偏空"), "bias 必須是 偏多／區間震盪／偏空"
    assert c.get("sections") and all(s.get("h") and s.get("p") for s in c["sections"]), "sections 格式錯誤"
    base.update(bias=c["bias"], headline=c["headline"], sections=c["sections"], by="claude",
                generated_at=dt.datetime.now().strftime("%Y-%m-%d %H:%M"))
    if c.get("support") or c.get("resistance"):
        base["levels"] = {k: round(c[k]) for k in ("support", "resistance") if c.get(k)}
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(base, fh, ensure_ascii=False, indent=1)
    print("輸出", out_path, "：", base["headline"])


def main():
    if len(sys.argv) >= 5 and sys.argv[1] == "--merge":
        return merge(sys.argv[2], sys.argv[3], sys.argv[4])
    with open(os.path.join(P_DIR, "latest.json"), encoding="utf-8") as fh:
        D = json.load(fh)
    dpath = os.path.join(P_DIR, "daytrade.json")
    if os.path.exists(dpath):
        with open(dpath, encoding="utf-8") as fh:
            D["daytrade"] = json.load(fh)
    # 波段名單（選股程式產生）與追蹤清單（環境變數 SWING_WATCH 或 data/premarket/swing_watch.json）
    for key, path in (("swing", os.path.join(P_DIR, "swing.json")),
                      ("swing_watch", os.environ.get("SWING_WATCH") or os.path.join(P_DIR, "swing_watch.json"))):
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                D[key] = json.load(fh)
    rule = rule_report(D)
    rep, by = rule, "rule"
    if os.environ.get("ANTHROPIC_API_KEY") and "--rule" not in sys.argv:
        try:
            rep, by = claude_report(D, rule), "claude"
        except Exception as e:  # noqa
            print("  Claude 撰寫失敗，改用規則版：", e)
    cal = D.get("calendar") or {}
    out = {
        "date": cal.get("today"),
        # 收盤後（14 點以後）產生的資料是給下一個交易日開盤前看的
        "for_trading_day": cal.get("today") if cal.get("today_is_trading_day") and str(D.get("generated_at", ""))[11:13] < "14"
        else cal.get("next_trading_day"),
        "session_date": D.get("session_date"),
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "data_generated_at": D.get("generated_at"),
        "by": by,
        **rep,
        "missing": list((D.get("errors") or {}).keys()),
        "tables": {
            "opt_date": g(D, "opt", "date"), "opt": g(D, "opt", "latest"),
            "opt_prev_date": g(D, "opt", "prev_date"),
            "opt_signal": opt_signal(D.get("opt")), "opt_hist": opt_hist(D.get("opt")),
            "fut": {k: {"name": v.get("name"), "date": v.get("date"), "latest": v.get("latest")}
                    for k, v in (D.get("fut") or {}).items()},
            "pcr": g(D, "pcr", "latest"),
            "daytrade_date": g(D, "daytrade", "date"), "daytrade": pick_daytrade(D)[1],
            "swing_date": g(D, "swing", "date"), "swing_new": pick_swing(D)[1], "swing_watch": pick_swing(D)[2],
        },
        "disclaimer": DISCLAIMER,
    }
    with open(os.path.join(P_DIR, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    print(f"輸出 data/premarket/report.json（{by}）：{out['headline']}")
    if "--watch-out" in sys.argv:  # 產生新的追蹤清單（排程推到 premarket-ai 分支）
        wpath = sys.argv[sys.argv.index("--watch-out") + 1]
        with open(wpath, "w", encoding="utf-8") as fh:
            json.dump(update_watch(D, cal.get("today") or dt.date.today().isoformat()), fh, ensure_ascii=False, indent=1)
        print("輸出追蹤清單", wpath)
    if "--print" in sys.argv:
        for s in out["sections"]:
            print("\n" + s["h"])
            for x in s["p"]:
                print("  " + x)


if __name__ == "__main__":
    main()
