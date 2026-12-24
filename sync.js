/* 跨裝置同步：Google 登入 + Firebase Firestore
 * 未設定 firebase-config.js 或未登入時，資料只存在本機瀏覽器（localStorage），功能照常。
 * 登入後，自選股、選股條件、我的組合、模擬下單會存到 users/{uid} 這份文件，任何裝置登入同一個 Google 帳號就會同步。
 */
(function () {
  const KEYS = ["twscreen-pins", "twscreen-v2", "twscreen-combos", "twscreen-trade-v1", "twscreen-live-v1"];
  const SDK = "https://www.gstatic.com/firebasejs/10.12.2/";
  const listeners = [];
  let db = null, user = null, ready = false, applying = false, timer = null, lastSent = "";
  const api = {
    onRemote(fn) { listeners.push(fn); },
    changed() { if (user && !applying) { clearTimeout(timer); timer = setTimeout(push, 800); } },
    get user() { return user; },
  };
  window.twSync = api;

  const cfg = window.TW_FIREBASE;
  const box = document.getElementById("syncBox");
  if (!box) return;
  if (!cfg || !cfg.apiKey) { box.innerHTML = ""; return; }

  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const local = () => { const o = {}; for (const k of KEYS) { try { const v = localStorage.getItem(k); if (v != null) o[k] = v; } catch (e) {} } return o; };
  const hasData = o => { try { return (o["twscreen-pins"] && JSON.parse(o["twscreen-pins"]).length > 0) || (o["twscreen-combos"] && JSON.parse(o["twscreen-combos"]).length > 0) || (o["twscreen-trade-v1"] && JSON.parse(o["twscreen-trade-v1"]).trades.length > 0); } catch (e) { return false; } };
  function applyRemote(data) {
    applying = true;
    try { for (const k of KEYS) { if (typeof data[k] === "string") localStorage.setItem(k, data[k]); } } catch (e) {}
    applying = false;
    listeners.forEach(fn => { try { fn(); } catch (e) { console.error(e); } });
  }
  function push() {
    if (!user || !db) return;
    const o = local(); const s = JSON.stringify(o);
    if (s === lastSent) return;
    lastSent = s;
    db.collection("users").doc(user.uid).set({ ...o, updatedAt: Date.now() }).then(() => status("已同步")).catch(e => status("同步失敗：" + (e.code || e.message)));
  }
  function status(t) { const el = document.getElementById("syncSt"); if (el) el.textContent = t; }
  function render() {
    if (!ready) { box.innerHTML = '<span class="syncst">連線中…</span>'; return; }
    box.innerHTML = user
      ? `<span class="syncst"><b>${esc(user.displayName || user.email)}</b>　<span id="syncSt">已同步</span></span><button type="button" id="syncOut">登出</button>`
      : `<button type="button" id="syncIn">用 Google 登入同步</button>`;
    const i = document.getElementById("syncIn"), o = document.getElementById("syncOut");
    if (i) i.onclick = () => firebase.auth().signInWithPopup(new firebase.auth.GoogleAuthProvider()).catch(e => {
      if (e.code === "auth/popup-blocked" || e.code === "auth/operation-not-supported-in-this-environment") firebase.auth().signInWithRedirect(new firebase.auth.GoogleAuthProvider());
      else if (e.code !== "auth/popup-closed-by-user") alertBox("登入失敗：" + (e.code || e.message));
    });
    if (o) o.onclick = () => firebase.auth().signOut();
  }
  // 頁面內的提示框（不用瀏覽器的 alert/confirm）
  function alertBox(msg, buttons) {
    return new Promise(res => {
      const d = document.createElement("div");
      d.className = "syncdlg";
      d.innerHTML = `<div><p>${esc(msg)}</p><div class="syncbtns">${(buttons || [["好", true]]).map(([t], i) => `<button type="button" data-i="${i}">${esc(t)}</button>`).join("")}</div></div>`;
      d.addEventListener("click", e => { const b = e.target.closest("button[data-i]"); if (!b) return; d.remove(); res((buttons || [["好", true]])[+b.dataset.i][1]); });
      document.body.appendChild(d);
    });
  }
  let unsub = null;
  async function onLogin(u) {
    user = u; render();
    if (unsub) { unsub(); unsub = null; }
    if (!u) return;
    const ref = db.collection("users").doc(u.uid);
    const snap = await ref.get().catch(e => { status("讀取失敗：" + (e.code || e.message)); return null; });
    if (!snap) return;
    const mine = local();
    if (!snap.exists) { push(); }
    else {
      const remote = snap.data();
      const same = KEYS.every(k => (remote[k] || null) === (mine[k] || null));
      const conflict = KEYS.some(k => remote[k] && mine[k] && remote[k] !== mine[k]);
      if (!same && !conflict) {
        // 只是其中一邊沒有某項資料（例如剛新增的功能）：互相補齊，不用問
        applyRemote(remote); push();
      } else if (!same && hasData(mine)) {
        const useLocal = await alertBox("這台裝置和雲端的資料不同。要用哪一份？", [["用雲端的資料", false], ["用這台裝置的資料覆蓋雲端", true]]);
        if (useLocal) push(); else { lastSent = JSON.stringify(KEYS.reduce((o, k) => (typeof remote[k] === "string" && (o[k] = remote[k]), o), {})); applyRemote(remote); }
      } else if (!same) { applyRemote(remote); }
    }
    unsub = ref.onSnapshot(s => {
      if (!s.exists || s.metadata.hasPendingWrites) return;
      const r = s.data(), cur = local();
      if (KEYS.some(k => typeof r[k] === "string" && r[k] !== cur[k])) { lastSent = ""; applyRemote(r); status("已從其他裝置更新"); }
    });
  }
  const load = src => new Promise((ok, no) => { const s = document.createElement("script"); s.src = SDK + src; s.onload = ok; s.onerror = no; document.head.appendChild(s); });
  render();
  load("firebase-app-compat.js").then(() => Promise.all([load("firebase-auth-compat.js"), load("firebase-firestore-compat.js")])).then(() => {
    firebase.initializeApp(cfg);
    db = firebase.firestore();
    ready = true; render();
    firebase.auth().onAuthStateChanged(onLogin);
  }).catch(() => { box.innerHTML = '<span class="syncst">同步服務載入失敗</span>'; });
})();
