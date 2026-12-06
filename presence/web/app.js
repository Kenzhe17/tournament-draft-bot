/* r!z3 Presence — SPA */
"use strict";

const BASE = location.pathname.replace(/\/$/, "").endsWith("/presence")
  ? "/presence"
  : location.pathname.startsWith("/presence/")
    ? "/presence"
    : "";
const app = document.getElementById("app");
const navManage = document.getElementById("nav-manage");
const navServer = document.getElementById("nav-server");

let CATALOG = null;
let ME = null;

async function api(path, options = {}) {
  const res = await fetch(BASE + path, {
    credentials: "same-origin",
    headers: options.body ? { "Content-Type": "application/json" } : {},
    ...options,
  });
  if (res.status === 401) return { __unauthorized: true };
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `http_${res.status}`);
  return data;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function discordPreview(t, details, state) {
  return `
  <div class="discord-preview">
    <div class="app-icon">r!z3</div>
    <div class="pv-lines">
      <div class="pv-name">Играет <span class="game">r!z3</span></div>
      <div class="pv-details">${esc(details)}</div>
      <div class="pv-state">${esc(state)}</div>
    </div>
    <div class="pv-asset" style="background-image:url('${t.large_image}')"></div>
  </div>`;
}

function notice(kind, html) {
  return `<div class="notice ${kind}">${html}</div>`;
}

/* ------------------------------ gallery ------------------------------ */

async function renderGallery() {
  if (!CATALOG) {
    const data = await api("/api/catalog");
    CATALOG = data.templates;
    if (navServer && data.invite_url) navServer.href = data.invite_url;
  }
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  const connected = params.get("connected") === "1";

  const cards = CATALOG.map((t) => {
    const isCurrent = ME && ME.authenticated && ME.template_id === t.id;
    const btn = ME && ME.authenticated
      ? `<button class="btn ${isCurrent ? "btn-ghost" : "btn-primary"}" data-install="${t.id}" ${isCurrent ? "disabled" : ""}>
           ${isCurrent ? "Текущее оформление" : "Установить"}
         </button>`
      : `<a class="btn btn-primary" href="${BASE}/api/auth/start?template=${t.id}&next_path=%2F%23%2F%3Fconnected%3D1">Установить</a>`;
    return `
    <article class="card ${isCurrent ? "active" : ""}">
      <div class="card-art">
        <img src="${t.large_image}" alt="${esc(t.title)}" loading="lazy">
        <span class="chip">${esc(t.title)}</span>
      </div>
      <div class="card-body">
        <div>
          <div class="card-title">${esc(t.title)}</div>
          <div class="card-tag">${esc(t.tagline)}</div>
        </div>
        ${discordPreview(t, t.details, t.state)}
        ${btn}
      </div>
    </article>`;
  }).join("");

  app.innerHTML = `
    <section class="view">
      <div class="hero">
        <h1>Твой профиль. <em>Твоя атмосфера.</em></h1>
        <p>Выбери оформление — и оно появится в Discord как активность. Без программ, без токенов, без лишних шагов.</p>
      </div>
      ${connected ? notice("ok", "Готово — активность установлена. Управлять можно в разделе «Моя активность».") : ""}
      <div class="gallery">${cards}</div>
    </section>`;

  app.querySelectorAll("[data-install]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      btn.textContent = "Применяем…";
      try {
        await api("/api/user/template", {
          method: "POST",
          body: JSON.stringify({ template_id: btn.dataset.install }),
        });
        await refreshMe();
        renderGallery();
      } catch (e) {
        btn.disabled = false;
        btn.textContent = "Установить";
        alert("Не удалось применить: " + e.message);
      }
    });
  });
}

/* ------------------------------ manage ------------------------------- */

async function renderManage() {
  ME = await api("/api/me");
  if (ME.__unauthorized || !ME.authenticated) {
    app.innerHTML = `
      <section class="view">
        <div class="empty">
          <h2>Войдите через Discord</h2>
          <p class="muted" style="margin-bottom:20px">Управление активностью доступно после авторизации — это займёт один клик.</p>
          <a class="btn btn-primary" style="max-width:280px;margin:0 auto" href="${BASE}/api/auth/start?next_path=%2F%23%2Fmanage">Войти через Discord</a>
        </div>
      </section>`;
    navManage.hidden = true;
    return;
  }
  navManage.hidden = false;
  if (!CATALOG) CATALOG = (await api("/api/catalog")).templates;

  const t = CATALOG.find((x) => x.id === ME.template_id) || CATALOG[0];
  const statusOn = ME.enabled && ME.status === "active" && ME.session_active;
  const pill = ME.kill_switch
    ? `<span class="status-pill off"><span class="dot"></span>Сервис временно отключён</span>`
    : statusOn
      ? `<span class="status-pill on"><span class="dot"></span>Активность в профиле</span>`
      : ME.enabled
        ? `<span class="status-pill off"><span class="dot"></span>Подключение…</span>`
        : `<span class="status-pill off"><span class="dot"></span>Активность выключена</span>`;

  const avatarHtml = ME.avatar
    ? `<img src="https://cdn.discordapp.com/avatars/${appUserId()}/${ME.avatar}.png" alt="">`
    : esc((ME.username || "?")[0].toUpperCase());

  const picks = CATALOG.map((x) => `
    <button class="tpl-pick ${x.id === ME.template_id ? "selected" : ""}" data-tpl="${x.id}">
      <img src="${x.small_image}" alt="${esc(x.title)}" loading="lazy">
      <span class="tpl-name">${esc(x.title)}</span>
    </button>`).join("");

  app.innerHTML = `
    <section class="view">
      <div class="manage-head">
        <div class="avatar">${avatarHtml}</div>
        <div>
          <h2>${esc(ME.username)}</h2>
          <div class="muted">Discord-профиль</div>
        </div>
        <div style="margin-left:auto">${pill}</div>
      </div>

      ${ME.last_error && !statusOn ? notice("err", "Последняя ошибка публикации: " + esc(ME.last_error) + ". Мы автоматически повторим.") : ""}

      <div class="section">
        <h3>Оформление</h3>
        <div class="template-grid">${picks}</div>
      </div>

      <div class="section">
        <h3>Текущий предпросмотр</h3>
        ${discordPreview(t, ME.details, ME.state)}
      </div>

      <div class="section">
        <h3>Текст активности <span class="muted" style="text-transform:none;letter-spacing:0;font-weight:400">(необязательно)</span></h3>
        <form class="form-grid" id="text-form">
          <div class="field">
            <label for="f-details">Основная строка</label>
            <input id="f-details" maxlength="128" value="${esc(ME.details)}" placeholder="${esc(t.details)}">
            <div class="hint">Например: «в хорошей компании» — до 128 символов.</div>
          </div>
          <div class="field">
            <label for="f-state">Вторая строка</label>
            <input id="f-state" maxlength="128" value="${esc(ME.state)}" placeholder="${esc(t.state)}">
          </div>
          <button class="btn btn-ghost" type="submit">Сохранить текст</button>
        </form>
      </div>

      <div class="section">
        <div class="form-grid">
          ${ME.enabled
            ? `<button class="btn btn-ghost" id="btn-disable">Выключить активность</button>`
            : `<button class="btn btn-primary" id="btn-enable">Включить активность</button>`}
        </div>
      </div>

      <div class="section">
        <div class="danger-zone">
          <h3>Данные и доступ</h3>
          <p>Отзыв доступа удалит сохранённые токены, активность и все данные этого сервиса. Действие необратимо.</p>
          <button class="btn btn-danger" id="btn-revoke" style="max-width:280px">Отозвать доступ и удалить данные</button>
        </div>
      </div>
    </section>`;

  app.querySelectorAll("[data-tpl]").forEach((b) => {
    b.addEventListener("click", async () => {
      app.querySelectorAll("[data-tpl]").forEach((x) => x.classList.remove("selected"));
      b.classList.add("selected");
      await api("/api/user/template", { method: "POST", body: JSON.stringify({ template_id: b.dataset.tpl }) });
      await refreshMe();
    });
  });

  document.getElementById("text-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const details = document.getElementById("f-details").value;
    const state = document.getElementById("f-state").value;
    await api("/api/user/text", { method: "POST", body: JSON.stringify({ details, state }) });
    await refreshMe();
  });

  const disableBtn = document.getElementById("btn-disable");
  if (disableBtn) disableBtn.addEventListener("click", async () => {
    disableBtn.disabled = true;
    await api("/api/user/toggle", { method: "POST", body: JSON.stringify({ enabled: false }) });
    renderManage();
  });
  const enableBtn = document.getElementById("btn-enable");
  if (enableBtn) enableBtn.addEventListener("click", async () => {
    enableBtn.disabled = true;
    enableBtn.textContent = "Включаем…";
    await api("/api/user/toggle", { method: "POST", body: JSON.stringify({ enabled: true }) });
    renderManage();
  });

  document.getElementById("btn-revoke").addEventListener("click", async () => {
    if (!confirm("Отозвать доступ и удалить все данные?")) return;
    await api("/api/user/revoke", { method: "POST" });
    location.hash = "#/";
    location.reload();
  });
}

function appUserId() {
  // discord_id берём из /api/me? Вернём через скрытое поле — проще: сохраним при загрузке me
  return ME && ME.discord_id ? ME.discord_id : "";
}

async function refreshMe() {
  ME = await api("/api/me");
}

/* ------------------------------ router ------------------------------- */

async function route() {
  const hash = location.hash || "#/";
  const path = hash.split("?")[0];
  navManage.hidden = !(ME && ME.authenticated);
  try {
    if (path === "#/manage") await renderManage();
    else if (path === "#/error") renderError();
    else await renderGallery();
  } catch (e) {
    app.innerHTML = `<section class="view"><div class="empty"><h2>Что-то пошло не так</h2><p class="muted">${esc(e.message)}</p><p style="margin-top:16px"><a class="btn btn-ghost btn-small" href="#/">На главную</a></p></div></section>`;
  }
}

function renderError() {
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  const reason = params.get("reason") || "";
  const texts = {
    denied: "Авторизация в Discord была отменена.",
    state: "Сессия авторизации устарела — попробуйте ещё раз.",
    exchange: "Не удалось завершить вход. Попробуйте позже.",
  };
  app.innerHTML = `<section class="view"><div class="empty"><h2>Не получилось войти</h2><p class="muted">${esc(texts[reason] || "Неизвестная ошибка.")}</p><p style="margin-top:16px"><a class="btn btn-primary btn-small" href="#/">К оформлениям</a></p></div></section>`;
}

(async function init() {
  try { ME = await api("/api/me"); } catch { ME = null; }
  navManage.hidden = !(ME && ME.authenticated);
  window.addEventListener("hashchange", route);
  await route();
})();
