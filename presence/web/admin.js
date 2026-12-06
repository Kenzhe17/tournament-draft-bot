/* Presence admin — минимальная панель */
"use strict";

const BASE = location.pathname.replace(/\/$/, "").endsWith("/presence") ? "/presence" : "";
const $ = (id) => document.getElementById(id);
let TOKEN = sessionStorage.getItem("pz_admin") || "";

async function api(path, options = {}) {
  const res = await fetch(BASE + path, {
    credentials: "same-origin",
    headers: { "X-Admin-Token": TOKEN, "Content-Type": "application/json" },
    ...options,
  });
  if (!res.ok) throw new Error(`http_${res.status}`);
  return res.json();
}

const TPL_NAMES = {
  closer: "Немного ближе", midnight: "После полуночи", ownpeople: "Свои люди",
  together: "Вместе", calm: "Вне суеты", ingame: "В игре",
};

function tbl(el, head, rows) {
  el.innerHTML = `<tr>${head.map(h => `<th>${h}</th>`).join("")}</tr>` +
    rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join("")}</tr>`).join("");
}

async function load() {
  const s = await api("/api/admin/stats");
  $("stats").innerHTML = [
    [s.users_total, "всего пользователей"],
    [s.users_enabled, "включено"],
    [s.users_active, "активных сессий"],
    [s.users_error, "с ошибками"],
    [s.invite_uses ? s.invite_uses.uses : "—", "использований инвайта"],
    [s.invite_joins_total || 0, "новых вступлений (оценка)"],
    [s.clicks ? Object.values(s.clicks).reduce((a,b)=>a+b,0) : 0, "кликов на сервер"],
    [s.worker && s.worker.last_tick ? Math.max(0, Math.round(Date.now()/1000 - s.worker.last_tick.at)) + "s назад" : "—", "worker tick"],
    [s.kill_switch ? "ВКЛ" : "выкл", "kill-switch"],
  ].map(([n,l]) => `<div class="stat"><div class="num">${n}</div><div class="lbl">${l}</div></div>`).join("");

  tbl($("tpl-table"), ["Шаблон", "Установок"],
    Object.entries(s.templates || {}).map(([k,v]) => [TPL_NAMES[k]||k, v]));
  tbl($("click-table"), ["Шаблон", "Кликов"],
    Object.entries(s.clicks || {}).map(([k,v]) => [TPL_NAMES[k]||k, v]));
  tbl($("err-table"), ["Ошибка", "Кол-во"],
    Object.entries(s.errors || {}).map(([k,v]) => [k, v]));

  if (s.invite_url) $("invite").value = s.invite_url;
}

async function refresh() { try { await load(); } catch(e){ $("login-err").textContent = "Ошибка: " + e.message; } }

$("login-btn").addEventListener("click", async () => {
  TOKEN = $("tok").value.trim();
  try { await load(); sessionStorage.setItem("pz_admin", TOKEN); $("login").hidden = true; $("panel").hidden = false; }
  catch { $("login-err").textContent = "Неверный токен или сервис недоступен."; }
});
if (TOKEN) { load().then(()=>{ $("login").hidden=true; $("panel").hidden=false; }).catch(()=>{}); }

$("save-invite").addEventListener("click", async () => {
  try {
    await api("/api/admin/invite-url", { method: "PUT", body: JSON.stringify({ invite_url: $("invite").value.trim() }) });
    $("saved").textContent = "Сохранено.";
  } catch { $("saved").textContent = "Ошибка сохранения."; $("saved").style.color = "var(--err)"; }
});

$("kill").addEventListener("click", async () => {
  const s = await api("/api/admin/stats").catch(()=>null);
  const target = !(s && s.kill_switch);
  if (!confirm(target ? "Включить kill-switch? Публикация активности остановится." : "Выключить kill-switch?")) return;
  await api("/api/admin/kill-switch", { method: "POST", body: JSON.stringify({ enabled: target }) });
  await refresh();
});
