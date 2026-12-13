/**
 * 即時看盤用的 Cloudflare Worker 轉接程式
 *
 * 證交所「基本市況報導」(mis.twse.com.tw) 的即時報價 API 不允許其他網站的網頁直接讀取（沒有 CORS 標頭），
 * 這個 Worker 代為向證交所要資料，再加上允許跨網站讀取的標頭回傳給看盤頁。
 * 只轉接報價這一個網址、只接受股票代號格式的參數，不會被拿去當成任意網址的轉接站。
 *
 * 用法：GET https://<你的 worker>.workers.dev/?ex_ch=tse_2330.tw|otc_6488.tw
 * 部署步驟見 README「即時看盤」一節。
 */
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

    const ex = new URL(req.url).searchParams.get("ex_ch") || "";
    const parts = ex.split("|").filter(Boolean);
    if (!parts.length || parts.length > 100 || !parts.every(p => /^(tse|otc)_[0-9A-Z]{4,6}\.tw$/.test(p))) {
      return json({ error: "ex_ch 格式不正確，例如 tse_2330.tw|otc_6488.tw" }, 400);
    }
    const api = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?json=1&delay=0&_=" + Date.now() +
      "&ex_ch=" + parts.join("%7C");
    try {
      const r = await fetch(api, {
        headers: {
          "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
          "Accept": "application/json, text/javascript, */*",
          "Referer": "https://mis.twse.com.tw/stock/fibest.jsp",
        },
        cf: { cacheTtl: 0 },
      });
      const text = await r.text();
      if (!r.ok) return json({ error: "證交所回應 " + r.status }, 502);
      return new Response(text, {
        headers: { ...cors, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
      });
    } catch (e) {
      return json({ error: "連不到證交所：" + e.message }, 502);
    }
  },
};
