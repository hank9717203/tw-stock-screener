/**
 * 多週期順勢進場（看盤頁用）
 *
 *  4H 定方向：4 小時 K 的轉折高點、低點同步墊高＝偏多，同步走低＝偏空，其餘＝盤整；
 *             再用 4H 的 200 EMA 確認（偏多要站上、偏空要跌破，不一致就當成方向未確認）。
 *  1H 找位置：1 小時 K 的轉折高低點，前後 0.25 倍 ATR 畫成支撐／壓力帶，相近的帶子合併。
 *  15M 卡進場：只做順 4H 方向的訊號，而且只看「已經收完」的 15 分 K：
 *      偏多：回踩支撐帶後出現反轉 K（吞噬或長下影線）且量放大，或帶量收盤突破壓力帶
 *      偏空：反彈到壓力帶後出現轉弱 K 且量放大，或帶量收盤跌破支撐帶
 *  量放大＝這根 15 分 K 的量 ≥ 前 20 根平均的 1.5 倍。
 *
 * 台股一天 9:00～13:30，4H K 線比照 TradingView：09:00～13:00 一根、13:00～13:30 一根。
 * 這支檔案只做計算，不碰畫面，瀏覽器與 Node 都能用（window.MTF / module.exports）。
 */
(function (root) {
  const P = {
    swing4h: 2,      // 4H 轉折：左右各 2 根都比它低（高）
    swing1h: 3,      // 1H 轉折：左右各 3 根
    lookback1h: 200, // 1H 只看最近 200 根（約 40 個交易日）
    zoneAtr: 0.25,   // 支撐壓力帶寬：轉折價 ± 0.25 倍 1H ATR
    volX: 1.5,       // 量放大門檻
    volN: 20,        // 量比較的根數
    touchN: 3,       // 回踩：最近 3 根 15 分 K 內碰過支撐帶
  };

  // 台北時間的日期與「幾點幾分」
  const tpeParts = t => { const d = new Date((t + 8 * 3600) * 1000); return { day: d.toISOString().slice(0, 10), min: d.getUTCHours() * 60 + d.getUTCMinutes() }; };
  // K 棒收完的時間：開始 + 週期，但不超過當天 13:30 收盤
  const endOf = (t, sec) => { const p = tpeParts(t), d0 = t - p.min * 60 - (t % 60); return Math.min(t + sec, d0 + (13 * 60 + 30) * 60); };

  /**
   * Yahoo 格式 {t,o,h,l,c,v,asof} → 已收完的 K 棒物件陣列
   * Yahoo 的台股資料約晚 20 分鐘，asof 是資料實際更新到的時間；
   * 最後那根「時間沒對齊週期」的是即時快照，不是 K 棒，丟掉。
   */
  function bars(raw, sec, now) {
    const out = [];
    if (!raw || !raw.t) return out;
    const cut = Math.min(now, raw.asof || now);
    for (let i = 0; i < raw.t.length; i++) {
      const t = raw.t[i], o = raw.o[i], h = raw.h[i], l = raw.l[i], c = raw.c[i];
      if (t % sec !== 0 || endOf(t, sec) > cut) continue;
      if ([o, h, l, c].some(x => x == null || !isFinite(x))) continue;
      out.push({ t, o, h, l, c, v: raw.v[i] || 0 });
    }
    return out;
  }
  // Yahoo 的 15 分 K 補上看盤頁自己用即時報價拼出來的 15 分 K（Yahoo 沒有的那幾根）
  function merge(ybs, live, now) {
    const m = new Map(ybs.map(b => [b.t, b]));
    for (const b of live || []) if (!m.has(b.t) && endOf(b.t, 900) <= now) m.set(b.t, { ...b, live: true });
    return [...m.values()].sort((a, b) => a.t - b.t);
  }

  // 1H → 4H：每天 13:00 前合成一根、13:00 之後合成一根
  function to4h(h1) {
    const out = [];
    let cur = null, key = "";
    for (const b of h1) {
      const p = tpeParts(b.t), k = p.day + (p.min < 13 * 60 ? "a" : "b");
      if (k !== key) { if (cur) out.push(cur); cur = { ...b }; key = k; }
      else { cur.h = Math.max(cur.h, b.h); cur.l = Math.min(cur.l, b.l); cur.c = b.c; cur.v += b.v; }
    }
    if (cur) out.push(cur);
    return out;
  }

  function ema(vals, n) {
    if (vals.length < n) return null;
    const k = 2 / (n + 1);
    let e = vals.slice(0, n).reduce((s, x) => s + x, 0) / n;
    for (let i = n; i < vals.length; i++) e = vals[i] * k + e * (1 - k);
    return e;
  }
  function atr(bs, n) {
    if (bs.length < 2) return null;
    const tr = [];
    for (let i = 1; i < bs.length; i++) tr.push(Math.max(bs[i].h - bs[i].l, Math.abs(bs[i].h - bs[i - 1].c), Math.abs(bs[i].l - bs[i - 1].c)));
    const s = tr.slice(-n);
    return s.reduce((a, x) => a + x, 0) / s.length;
  }
  // 轉折高低點：左右各 k 根都比它低（高）；同價時左邊用嚴格、右邊用寬鬆，避免重複
  function swings(bs, k) {
    const hi = [], lo = [];
    for (let i = k; i < bs.length - k; i++) {
      let isH = true, isL = true;
      for (let j = 1; j <= k; j++) {
        if (!(bs[i].h > bs[i - j].h && bs[i].h >= bs[i + j].h)) isH = false;
        if (!(bs[i].l < bs[i - j].l && bs[i].l <= bs[i + j].l)) isL = false;
      }
      if (isH) hi.push({ i, p: bs[i].h, t: bs[i].t });
      if (isL) lo.push({ i, p: bs[i].l, t: bs[i].t });
    }
    return { hi, lo };
  }

  // ---- 4H 定方向 ----
  function trend(h4) {
    const r = { dir: 0, struct: 0, ema200: null, close: null, text: "資料不足", hi: [], lo: [] };
    if (h4.length < 12) return r;
    const last = h4[h4.length - 1];
    r.close = last.c;
    r.ema200 = ema(h4.map(b => b.c), 200);
    const sw = swings(h4, P.swing4h);
    const H = sw.hi.slice(-2), L = sw.lo.slice(-2);
    r.hi = H; r.lo = L;
    if (H.length < 2 || L.length < 2) { r.text = "轉折點不足"; return r; }
    if (H[1].p > H[0].p && L[1].p > L[0].p) r.struct = 1;
    else if (H[1].p < H[0].p && L[1].p < L[0].p) r.struct = -1;
    // 結構被破壞：偏多卻收破最近的低點、偏空卻收過最近的高點
    if (r.struct === 1 && last.c < L[1].p) r.struct = 0;
    if (r.struct === -1 && last.c > H[1].p) r.struct = 0;
    const above = r.ema200 == null ? null : last.c >= r.ema200;
    if (r.struct === 0) r.text = "高低點沒有同步，盤整區間，減少進出";
    else if (above == null) { r.dir = r.struct; r.text = (r.struct > 0 ? "高低點同步墊高" : "高低點同步走低") + "（200 EMA 資料不足，只看高低點）"; }
    else if (r.struct > 0 && above) { r.dir = 1; r.text = "高低點同步墊高，且站上 200 EMA"; }
    else if (r.struct < 0 && !above) { r.dir = -1; r.text = "高低點同步走低，且在 200 EMA 下方"; }
    else r.text = (r.struct > 0 ? "高低點墊高，但還在 200 EMA 下方" : "高低點走低，但還在 200 EMA 上方") + "，方向未確認";
    return r;
  }

  // ---- 1H 找位置 ----
  function zones(h1) {
    const bs = h1.slice(-P.lookback1h);
    const a = atr(bs, 14);
    if (!a || bs.length < 20) return { atr: a, list: [] };
    const sw = swings(bs, P.swing1h), w = a * P.zoneAtr;
    const raw = [...sw.hi.map(x => ({ ...x, k: "前高" })), ...sw.lo.map(x => ({ ...x, k: "前低" }))]
      .map(x => ({ bot: x.p - w, top: x.p + w, mid: x.p, n: 1, k: x.k, t: x.t }))
      .sort((x, y) => x.bot - y.bot);
    const list = [];
    for (const z of raw) {
      const p = list[list.length - 1];
      if (p && z.bot <= p.top && Math.max(p.top, z.top) - p.bot <= 4 * w) { // 重疊就合併（帶寬最多 1 倍 ATR），碰到越多次越有力
        p.mid = (p.mid * p.n + z.mid) / (p.n + 1); p.top = Math.max(p.top, z.top); p.n++;
        if (z.k !== p.k) p.k = "前高前低"; p.t = Math.max(p.t, z.t);
      } else { if (p && z.bot < p.top) z.bot = p.top; list.push({ ...z }); } // 不合併時切開，帶子不重疊
    }
    return { atr: a, list };
  }
  const below = (zs, px) => zs.filter(z => z.mid < px).sort((a, b) => b.mid - a.mid)[0] || null;
  const above = (zs, px) => zs.filter(z => z.mid > px).sort((a, b) => a.mid - b.mid)[0] || null;

  // ---- 15M 卡進場 ----
  function entry(dir, m15, zs, a) {
    const r = { kind: "", sig: 0, text: "", bar: null, volR: null, stop: null, target: null };
    if (m15.length < P.volN + 2) { r.text = "15 分 K 資料不足"; return r; }
    const last = m15[m15.length - 1], prev = m15[m15.length - 2];
    const vs = m15.slice(-P.volN - 1, -1).map(b => b.v), va = vs.reduce((s, x) => s + x, 0) / vs.length;
    r.bar = last; r.volR = va > 0 ? last.v / va : null;
    const volOk = r.volR != null && r.volR >= P.volX;
    const body = Math.abs(last.c - last.o), rng = last.h - last.l || 1e-9;
    const lowWick = Math.min(last.o, last.c) - last.l, upWick = last.h - Math.max(last.o, last.c);
    const bullRev = last.c > last.o && (last.c > prev.h || (prev.c < prev.o && last.c >= prev.o)) || (lowWick >= 2 * body && last.c - last.l >= rng * 0.6);
    const bearRev = last.c < last.o && (last.c < prev.l || (prev.c > prev.o && last.c <= prev.o)) || (upWick >= 2 * body && last.h - last.c >= rng * 0.6);
    const recent = m15.slice(-P.touchN);
    const near = a ? a * 0.5 : 0;
    const S = below(zs, last.c), R = above(zs, last.c);
    r.S = S; r.R = R;
    if (dir === 0) { r.text = "4H 盤整，先觀望"; return r; }
    if (dir > 0) {
      const br = zs.filter(z => prev.c <= z.top && last.c > z.top).sort((x, y) => y.top - x.top)[0];
      if (br && last.c > last.o && volOk) {
        Object.assign(r, { kind: "breakout", sig: 1, text: `帶量突破壓力帶 ${fmt(br.bot)}～${fmt(br.top)}`, stop: br.bot, target: above(zs, br.top + 1e-9)?.mid ?? null });
        return r;
      }
      if (S && recent.some(b => b.l <= S.top) && last.c >= S.bot && bullRev && volOk) {
        Object.assign(r, { kind: "pullback", sig: 1, text: `回踩支撐帶 ${fmt(S.bot)}～${fmt(S.top)} 出現反轉 K`, stop: Math.min(S.bot, ...recent.map(b => b.l)), target: R?.mid ?? null });
        return r;
      }
      if (S && last.l <= S.top + near && last.c >= S.bot) r.text = `回到支撐帶 ${fmt(S.bot)}～${fmt(S.top)}，等 15 分 K 反轉＋量`;
      else if (R && R.bot - last.c <= near) r.text = `接近壓力帶 ${fmt(R.bot)}～${fmt(R.top)}，等帶量突破`;
      else if (S && last.c < S.bot) r.text = "跌破最近支撐帶，暫停做多";
      else r.text = "偏多，等回踩支撐或突破壓力";
    } else {
      const bd = zs.filter(z => prev.c >= z.bot && last.c < z.bot).sort((x, y) => x.bot - y.bot)[0];
      if (bd && last.c < last.o && volOk) {
        Object.assign(r, { kind: "breakdown", sig: -1, text: `帶量跌破支撐帶 ${fmt(bd.bot)}～${fmt(bd.top)}`, stop: bd.top, target: below(zs, bd.bot - 1e-9)?.mid ?? null });
        return r;
      }
      if (R && recent.some(b => b.h >= R.bot) && last.c <= R.top && bearRev && volOk) {
        Object.assign(r, { kind: "rally", sig: -1, text: `反彈到壓力帶 ${fmt(R.bot)}～${fmt(R.top)} 轉弱`, stop: Math.max(R.top, ...recent.map(b => b.h)), target: S?.mid ?? null });
        return r;
      }
      if (R && last.h >= R.bot - near && last.c <= R.top) r.text = `反彈到壓力帶 ${fmt(R.bot)}～${fmt(R.top)}，留意轉弱`;
      else if (S && last.c - S.top <= near) r.text = `接近支撐帶 ${fmt(S.bot)}～${fmt(S.top)}，留意跌破`;
      else r.text = "偏空，不宜做多";
    }
    return r;
  }
  const fmt = x => x == null ? "—" : x >= 1000 ? x.toFixed(0) : x >= 100 ? x.toFixed(1).replace(/\.0$/, "") : x.toFixed(2);

  /**
   * h1Raw、m15Raw：Worker 回傳的 {t,o,h,l,c,v,asof}；now：秒；live：看盤頁自己拼的 15 分 K
   * 回傳 {trend, zones, entry, m15, h4}
   */
  function analyze(h1Raw, m15Raw, now, live) {
    const h1 = bars(h1Raw, 3600, now);
    const h4 = to4h(h1);
    const m15 = merge(bars(m15Raw, 900, now), live, now);
    const tr = trend(h4), zn = zones(h1);
    const en = entry(tr.dir, m15, zn.list, zn.atr);
    return { trend: tr, zones: zn, entry: en, m15, h4 };
  }

  const api = { P, tpeParts, endOf, bars, merge, to4h, ema, atr, swings, trend, zones, entry, analyze };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.MTF = api;
})(typeof window !== "undefined" ? window : globalThis);
