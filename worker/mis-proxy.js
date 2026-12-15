/**
 * 即時看盤用的 Cloudflare Worker 轉接程式
 *
 * 證交所「基本市況報導」(mis.twse.com.tw) 的即時報價 API 不允許其他網站的網頁直接讀取（沒有 CORS 標頭），
 * 這個 Worker 代為向證交所要資料，再加上允許跨網站讀取的標頭回傳給看盤頁。
 * 只轉接報價這一個網址、只接受股票代號格式的參數，不會被拿去當成任意網址的轉接站。
 *
 * 用法：GET https://<你的 worker>.workers.dev/?ex_ch=tse_2330.tw|otc_6488.tw
 *   大盤指數：tse_t00.tw（加權指數）、otc_o00.tw（櫃買指數）
 * 盤中 K 線（多週期順勢訊號用）：GET https://<你的 worker>.workers.dev/?kline=2330.TW&interval=15m&range=5d
 *   大盤盤中走勢：kline=^TWII（加權）或 ^TWOII（櫃買），interval=5m&range=1d
 *   代為向 Yahoo 財經讀取 15 分、60 分 K 線（同樣只接受股票代號格式與固定的週期、範圍）。
 * 部署步驟見 README「即時看盤」一節。
 */
const INDEXES = ["tse_t00.tw", "otc_o00.tw"]; // 加權指數、櫃買指數
const ALLOW_ORIGIN = "*"; // 想只讓自己的網站使用，可改成 "https://<你的帳號>.github.io"

export default {
  async fetch(req) {
    const cors = {
      "Access-Control-Allow-Origin": ALLOW_ORIGIN,
      "Access-Control-Allow-Methods": "GET, OPTIONS",
      "Vary": "Origin",
    };
    if (req.method === "OPTIONS") return new Response(null, { headers: cors });
    const json = (obj, status = 200) =>
      new Response(JSON.stringify(obj), {
        status,
        headers: { ...cors, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
      });

    const params = new URL(req.url).searchParams;
    if (params.has("kline")) return kline(params, cors, json);
    const ex = params.get("ex_ch") || "";
    const parts = ex.split("|").filter(Boolean);
    if (!parts.length || parts.length > 100 || !parts.every(p => /^(tse|otc)_[0-9A-Z]{4,6}\.tw$/.test(p) || INDEXES.includes(p))) {
      return json({ error: "ex_ch 格式不正確，例如 tse_2330.tw|otc_6488.tw" }, 400);
    }
    // 證交所的 https 連線常被 Cloudflare 回 525（加密握手失敗），所以失敗時換 http 再試，最多 4 次
    const schemes = ["https", "http", "https", "http"];
    let last = "";
    for (let k = 0; k < schemes.length; k++) {
      if (k) await new Promise(r => setTimeout(r, 200 * k));
      const api = schemes[k] + "://mis.twse.com.tw/stock/api/getStockInfo.jsp?json=1&delay=0&_=" + Date.now() +
        "&ex_ch=" + parts.join("%7C");
      try {
        const r = await fetch(api, {
          headers: {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
            "Accept": "application/json, text/javascript, */*",
            "Referer": "https://mis.twse.com.tw/stock/fibest.jsp",
          },
          cf: { cacheTtl: 0, cacheEverything: false },
        });
        const text = await r.text();
        if (!r.ok) { last = "證交所回應 " + r.status; continue; }
        if (!text.trim().startsWith("{")) { last = "證交所回傳的不是報價資料"; continue; }
        return new Response(text, {
          headers: { ...cors, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
        });
      } catch (e) {
        last = "連不到證交所：" + e.message;
      }
    }
    return json({ error: last }, 502);
  },
};

// 盤中 K 線：轉接 Yahoo 財經的 chart API，只回傳時間與開高低收量
async function kline(params, cors, json) {
  const sym = params.get("kline") || "", interval = params.get("interval") || "", range = params.get("range") || "";
  if (!(/^[0-9A-Z]{4,6}\.(TW|TWO)$/.test(sym) || ["^TWII", "^TWOII"].includes(sym)) || !["5m", "15m", "60m"].includes(interval) ||
      !["1d", "5d", "1mo", "3mo", "6mo", "1y"].includes(range)) {
    return json({ error: "kline 參數不正確，例如 kline=2330.TW&interval=15m&range=5d" }, 400);
  }
  const api = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(sym)}?interval=${interval}&range=${range}&includePrePost=false`;
  try {
    const r = await fetch(api, {
      headers: { "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36" },
      cf: { cacheTtl: 30, cacheEverything: true },
    });
    const j = await r.json().catch(() => null);
    const res = j && j.chart && j.chart.result && j.chart.result[0];
    if (!r.ok || !res) return json({ error: "Yahoo 回應 " + r.status }, 502);
    const q = (res.indicators && res.indicators.quote && res.indicators.quote[0]) || {};
    return new Response(JSON.stringify({
      symbol: sym, interval, prev: (res.meta && (res.meta.previousClose ?? res.meta.chartPreviousClose)) || null, asof: (res.meta && res.meta.regularMarketTime) || null, t: res.timestamp || [],
      o: q.open || [], h: q.high || [], l: q.low || [], c: q.close || [], v: q.volume || [],
    }), { headers: { ...cors, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "max-age=30" } });
  } catch (e) {
    return json({ error: "連不到 Yahoo：" + e.message }, 502);
  }
}
