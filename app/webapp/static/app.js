import { evaluateEtbSum } from "./calc.js";

const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
if (tg) {
  tg.ready();
  tg.expand();
}

const state = {
  offline: !navigator.onLine,
  lang: "am",
  locales: null,
  user: null,
  shop: null,
  summary: null,
  customers: [],
  linkedTabs: [],
  mode: "owner", // "owner" | "customer" | "onboarding"
  activeTab: "home", // "home" | "owes" | "customers" | "settings"
  searchQuery: "",
  owesSort: "amount",
  owesData: null,
  sheet: null, // active modal/drawer descriptor
  busy: false,
};

function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function t(key, vars = {}) {
  const dict = (state.locales && state.locales[state.lang]) || {};
  let tpl = dict[key] || key;
  for (const [k, v] of Object.entries(vars)) {
    tpl = tpl.replaceAll(`{${k}}`, String(v ?? ""));
  }
  return tpl;
}

function haptic(type = "light") {
  try {
    if (tg && tg.HapticFeedback) {
      tg.HapticFeedback.impactOccurred(type);
    }
  } catch (_) {}
}

let toastTimer = null;
function showToast(msg) {
  const el = document.getElementById("toast-root");
  if (!el) return;
  el.innerHTML = `<div class="toast">${esc(msg)}</div>`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.innerHTML = "";
  }, 2600);
}

async function copyToClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);
    haptic("medium");
    showToast(t("wa_copied_toast"));
  } catch (_) {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    showToast(t("wa_copied_toast"));
  }
}

function randomNonce() {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

async function apiFetch(path, options = {}) {
  const initData = tg ? tg.initData || "" : "";
  const headers = {
    "X-Telegram-Init-Data": initData,
    ...(options.body ? { "Content-Type": "application/json" } : {}),
    ...(options.headers || {}),
  };
  try {
    const res = await fetch(path, { ...options, headers });
    state.offline = false;
    renderOfflineBanner();
    const data = await res.json().catch(() => ({}));
    return { status: res.status, ok: res.ok, data };
  } catch (err) {
    state.offline = true;
    renderOfflineBanner();
    throw err;
  }
}

function formatAge(days) {
  if (days <= 0) return t("age_today");
  if (days === 1) return t("age_yesterday");
  return t("age_days", { days });
}

function renderBalanceBadge(balanceType, balanceEtb) {
  const cur = esc(t("currency_etb"));
  if (balanceType === "owed") {
    return `<span class="badge owed">${esc(t("label_owed"))} ${esc(balanceEtb)} ${cur}</span>`;
  }
  if (balanceType === "credit") {
    return `<span class="badge credit">${esc(t("label_credit_surplus"))} ${esc(balanceEtb)} ${cur}</span>`;
  }
  return `<span class="badge paid">0 ${cur}</span>`;
}

function renderOfflineBanner() {
  const root = document.getElementById("offline-root");
  if (!root) return;
  if (!state.offline) {
    root.innerHTML = "";
    return;
  }
  const msg = state.locales
    ? t("wa_offline_banner")
    : "📡 ኢንተርኔት ተቋርጧል — ወደ ቻት ይመለሱ / Offline — use chat";
  const btnLabel = state.locales ? t("wa_btn_back_to_chat") : "Chat";
  root.innerHTML = `
    <div class="offline-banner">
      <span>${esc(msg)}</span>
      <button type="button" data-action="close-webapp">${esc(btnLabel)}</button>
    </div>
  `;
}

async function refreshBootstrap() {
  const res = await apiFetch("/api/bootstrap");
  if (res.status === 401) {
    renderNonTelegramNotice();
    return false;
  }
  if (!res.ok) return false;

  const d = res.data;
  state.locales = d.locales;
  state.user = d.user;
  state.lang = d.user.language || "am";
  state.shop = d.shop;
  state.summary = d.summary;
  state.customers = d.customers || [];
  state.linkedTabs = d.linked_tabs || [];

  if (state.shop) {
    if (state.mode === "onboarding") state.mode = "owner";
  } else if (state.linkedTabs.length > 0) {
    if (state.mode !== "onboarding") state.mode = "customer";
  } else {
    state.mode = "onboarding";
  }
  renderApp();
  return true;
}

async function loadWhoOwes(sort = state.owesSort) {
  state.owesSort = sort;
  const res = await apiFetch(`/api/who-owes?sort=${encodeURIComponent(sort)}`);
  if (res.ok) {
    state.owesData = res.data;
    renderApp();
  }
}

function renderNonTelegramNotice() {
  const app = document.getElementById("app");
  app.innerHTML = `
    <div class="container" style="padding-top:32px">
      <div class="empty-box">
        <div style="font-size:32px;margin-bottom:8px">📒</div>
        <strong>ደብተር Bot — Telegram Mini App</strong>
        <p style="font-size:14px;margin-top:8px">
          ይህን መተግበሪያ ለመጠቀም በቴሌግራም ውስጥ ከደብተር ቦት ይክፈቱት።<br/>
          Please open this Mini App from inside Telegram.
        </p>
      </div>
    </div>
  `;
}

function filteredCustomers() {
  const q = state.searchQuery.trim().toLowerCase();
  if (!q) return state.customers;
  return state.customers.filter((c) =>
    c.display_name.toLowerCase().includes(q)
  );
}

function renderOnboardingView() {
  const langBtn =
    state.lang === "am"
      ? `<button class="pill-btn" data-action="ob-lang" data-lang="en">🇬🇧 English</button>`
      : `<button class="pill-btn" data-action="ob-lang" data-lang="am">🇪🇹 አማርኛ</button>`;
  const backTabsBtn =
    state.linkedTabs.length > 0
      ? `<button class="pill-btn" data-action="switch-mode" data-mode="customer">${esc(t("wa_switch_to_my_tabs"))}</button>`
      : "";

  return `
    <div class="topbar">
      <h1 class="topbar-title">📒 ደብተር Bot</h1>
      <div style="display:flex;gap:6px">${backTabsBtn}${langBtn}</div>
    </div>
    <div class="container">
      <div class="kpi-card" style="margin-bottom:14px;white-space:pre-line;font-size:13px">
        ${esc(t("privacy_notice"))}
      </div>
      <form id="onboarding-form">
        <label style="display:flex;align-items:center;gap:10px;margin-bottom:14px;font-weight:700;font-size:14px">
          <input type="checkbox" id="ob-consent" checked style="width:20px;height:20px" />
          <span>${esc(t("btn_accept_privacy"))}</span>
        </label>
        <div style="font-size:14px;font-weight:700;margin-bottom:6px">${esc(t("ask_shop_name"))}</div>
        <input class="field-input" id="ob-shop-name" type="text" maxlength="60" required />
        <button class="btn btn-primary btn-block" type="submit" ${state.busy ? "disabled" : ""}>
          ${esc(t("wa_btn_save"))}
        </button>
      </form>
    </div>
  `;
}

function renderCustomerRow(c) {
  const linkDot = c.is_linked ? "🟢" : "⚪";
  return `
    <div class="list-card">
      <div class="cust-main" data-action="open-ledger" data-cid="${c.id}">
        <div class="cust-name">${linkDot} ${esc(c.display_name)}</div>
        <div class="cust-meta">${renderBalanceBadge(c.balance_type, c.balance_etb)}</div>
      </div>
      <div class="row-actions">
        <button class="btn btn-sm btn-owed" data-action="open-entry" data-type="credit" data-cid="${c.id}">${esc(t("btn_cust_credit"))}</button>
        <button class="btn btn-sm btn-paid" data-action="open-entry" data-type="payment" data-cid="${c.id}">${esc(t("btn_cust_payment"))}</button>
      </div>
    </div>
  `;
}

function renderOwnerHomeTab() {
  const s = state.summary || {
    date_label: "",
    credit_today_etb: "0",
    payments_today_etb: "0",
    total_outstanding_etb: "0",
    debtors_count: 0,
  };
  const cur = esc(t("currency_etb"));
  const custs = filteredCustomers().slice(0, 25);

  return `
    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">${esc(t("wa_kpi_today_credit"))}</div>
        <div class="kpi-val owed">${esc(s.credit_today_etb)} ${cur}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">${esc(t("wa_kpi_today_paid"))}</div>
        <div class="kpi-val paid">${esc(s.payments_today_etb)} ${cur}</div>
      </div>
      <div class="kpi-card wide">
        <div class="kpi-label">${esc(t("wa_kpi_total_owed"))} (${s.debtors_count})</div>
        <div class="kpi-val owed">${esc(s.total_outstanding_etb)} ${cur}</div>
      </div>
    </div>

    <input
      class="search-box"
      id="cust-search-input"
      type="search"
      placeholder="${esc(t("wa_search_placeholder"))}"
      value="${esc(state.searchQuery)}"
    />

    <div class="section-header">
      <span>${esc(t("wa_quick_customers_title"))}</span>
      <button class="pill-btn" data-action="open-add-customer">${esc(t("btn_add_customer"))}</button>
    </div>

    ${
      custs.length === 0
        ? `<div class="empty-box">${esc(
            state.customers.length === 0
              ? t("customers_empty")
              : t("customers_search_none", { query: state.searchQuery })
          )}</div>`
        : custs.map(renderCustomerRow).join("")
    }
  `;
}

function renderOwnerOwesTab() {
  const d = state.owesData;
  const cur = esc(t("currency_etb"));
  const items = d ? d.items : state.customers.filter((c) => c.balance_santim > 0);
  const totalOwed = d
    ? d.total_owed_etb
    : (state.summary ? state.summary.total_outstanding_etb : "0");

  return `
    <div class="segmented">
      <button class="${state.owesSort === "amount" ? "active" : ""}" data-action="sort-owes" data-sort="amount">
        ${esc(t("btn_sort_by_amount"))}
      </button>
      <button class="${state.owesSort === "age" ? "active" : ""}" data-action="sort-owes" data-sort="age">
        ${esc(t("btn_sort_by_age"))}
      </button>
    </div>

    <div class="kpi-card" style="margin-bottom:12px">
      <div class="kpi-label">${esc(t("wa_kpi_total_owed"))} (${items.length})</div>
      <div class="kpi-val owed">${esc(totalOwed)} ${cur}</div>
    </div>

    ${
      items.length === 0
        ? `<div class="empty-box" style="white-space:pre-line">${esc(t("who_owes_empty"))}</div>`
        : items
            .map(
              (c) => `
            <div class="list-card">
              <div class="cust-main" data-action="open-ledger" data-cid="${c.id}">
                <div class="cust-name">${c.is_linked ? "🟢" : "⚪"} ${esc(c.display_name)}</div>
                <div class="cust-meta">
                  ${renderBalanceBadge("owed", c.balance_etb)}
                  <span style="margin-left:6px">⏳ ${esc(formatAge(c.days_overdue))}</span>
                </div>
              </div>
              <div class="row-actions">
                <button class="btn btn-sm btn-outline" data-action="remind-cust" data-cid="${c.id}">🔔</button>
                <button class="btn btn-sm btn-paid" data-action="open-entry" data-type="payment" data-cid="${c.id}">${esc(t("btn_cust_payment"))}</button>
              </div>
            </div>
          `
            )
            .join("")
    }
  `;
}

function renderOwnerCustomersTab() {
  const custs = filteredCustomers();
  return `
    <button class="btn btn-primary btn-block" style="margin-bottom:12px" data-action="open-add-customer">
      ${esc(t("btn_add_customer"))}
    </button>
    <input
      class="search-box"
      id="cust-search-input"
      type="search"
      placeholder="${esc(t("wa_search_placeholder"))}"
      value="${esc(state.searchQuery)}"
    />
    ${
      custs.length === 0
        ? `<div class="empty-box">${esc(
            state.customers.length === 0
              ? t("customers_empty")
              : t("customers_search_none", { query: state.searchQuery })
          )}</div>`
        : custs.map(renderCustomerRow).join("")
    }
  `;
}

function renderOwnerSettingsTab() {
  const shop = state.shop;
  const sumStatus = shop.daily_summary_enabled
    ? t("summary_status_on")
    : t("summary_status_off");
  const toggleBtnText = shop.daily_summary_enabled
    ? t("btn_toggle_summary_off")
    : t("btn_toggle_summary_on");

  return `
    <div class="kpi-card" style="margin-bottom:12px;white-space:pre-line;font-size:14px">
      ${esc(t("settings_panel", { shop_name: shop.name, summary_status: sumStatus }))}
    </div>
    <div style="display:grid;gap:10px">
      <button class="btn btn-outline btn-block" data-action="toggle-summary">${esc(toggleBtnText)}</button>
      <button class="btn btn-outline btn-block" data-action="toggle-lang">${esc(t("btn_switch_lang"))}</button>
      <button class="btn btn-outline btn-block" data-action="open-rename-shop">${esc(t("btn_rename_shop"))}</button>
    </div>
  `;
}

function renderCustomerMyTabsMode() {
  const switchBtn = state.shop
    ? `<button class="pill-btn" data-action="switch-mode" data-mode="owner">${esc(t("wa_switch_to_my_shop"))}</button>`
    : `<button class="pill-btn" data-action="switch-mode" data-mode="onboarding">${esc(t("wa_open_new_shop"))}</button>`;

  return `
    <div class="topbar">
      <h1 class="topbar-title">${esc(t("wa_switch_to_my_tabs"))}</h1>
      <div style="display:flex;gap:6px">
        ${switchBtn}
        <button class="pill-btn" data-action="toggle-lang">${esc(t("btn_switch_lang"))}</button>
      </div>
    </div>
    <div class="container">
      ${
        state.linkedTabs.length === 0
          ? `<div class="empty-box" style="white-space:pre-line">${esc(t("my_tabs_empty"))}</div>`
          : state.linkedTabs
              .map(
                (tab) => `
              <div class="list-card" data-action="open-my-tab" data-cid="${tab.customer_id}" style="cursor:pointer">
                <div class="cust-main">
                  <div class="cust-name">🏪 ${esc(tab.shop_name)}</div>
                  <div class="cust-meta">👤 ${esc(tab.customer_name)}</div>
                </div>
                <div>${renderBalanceBadge(tab.balance_type, tab.balance_etb)}</div>
              </div>
            `
              )
              .join("")
      }
    </div>
  `;
}

function renderSheet() {
  const s = state.sheet;
  if (!s) return "";
  const cur = esc(t("currency_etb"));

  if (s.kind === "entry") {
    const c = s.customer;
    const isCredit = s.entryType === "credit";
    const title = isCredit
      ? `${t("btn_cust_credit")} — ${c.display_name}`
      : `${t("btn_cust_payment")} — ${c.display_name}`;
    const calc = evaluateEtbSum(s.amountRaw || "");
    const calcPreview =
      calc.ok && calc.isMultiTerm
        ? `<div style="font-weight:800;color:var(--primary)">${esc(
            t("wa_calc_total", { total: calc.formattedEtb, currency: t("currency_etb") })
          )}</div>`
        : "";
    const fullPayBtn =
      !isCredit && c.balance_santim > 0
        ? `<button type="button" class="btn btn-paid btn-block" style="margin-bottom:10px" data-action="fill-full-pay" data-amount="${esc(
            c.balance_etb.replace(/,/g, "")
          )}">${esc(t("btn_pay_full", { amount: c.balance_etb, currency: t("currency_etb") }))}</button>`
        : "";

    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-header">
            <h2 class="sheet-title">${esc(title)}</h2>
            <button class="pill-btn" data-action="close-sheet">✖️</button>
          </div>
          <div style="margin-bottom:12px">${renderBalanceBadge(c.balance_type, c.balance_etb)}</div>
          ${fullPayBtn}
          <form id="entry-form">
            <div class="calc-row">
              <span>${esc(t("wa_calc_hint"))}</span>
              <button type="button" class="pill-btn" data-action="append-plus">➕ +</button>
            </div>
            <input
              class="field-input"
              id="entry-amount-input"
              type="text"
              inputmode="decimal"
              placeholder="150"
              value="${esc(s.amountRaw || "")}"
              required
            />
            ${calcPreview}
            <input
              class="field-input"
              id="entry-note-input"
              type="text"
              maxlength="120"
              placeholder="${esc(t("wa_note_placeholder"))}"
              value="${esc(s.noteRaw || "")}"
            />
            ${s.errorMsg ? `<div style="color:var(--danger);font-size:13px;margin-bottom:8px">${esc(s.errorMsg)}</div>` : ""}
            <button class="btn btn-primary btn-block" type="submit" ${state.busy ? "disabled" : ""}>
              ${esc(t("wa_btn_save"))}
            </button>
          </form>
        </div>
      </div>
    `;
  }

  if (s.kind === "overpay_confirm") {
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-header">
            <h2 class="sheet-title">⚠️</h2>
            <button class="pill-btn" data-action="close-sheet">✖️</button>
          </div>
          <p style="white-space:pre-line;font-size:14px">${esc(
            t("confirm_overpayment", {
              name: s.customer.display_name,
              owed_amount: s.owedEtb,
              paid_amount: s.paidEtb,
              surplus_amount: s.surplusEtb,
              currency: t("currency_etb"),
            })
          )}</p>
          <div style="display:grid;gap:8px;margin-top:14px">
            <button class="btn btn-primary btn-block" data-action="confirm-overpay-submit" ${state.busy ? "disabled" : ""}>
              ${esc(t("btn_confirm_overpay_yes"))}
            </button>
            <button class="btn btn-outline btn-block" data-action="close-sheet">${esc(t("btn_cancel"))}</button>
          </div>
        </div>
      </div>
    `;
  }

  if (s.kind === "add_customer" || s.kind === "edit_customer") {
    const isEdit = s.kind === "edit_customer";
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-header">
            <h2 class="sheet-title">${esc(isEdit ? t("btn_cust_edit") : t("btn_add_customer"))}</h2>
            <button class="pill-btn" data-action="close-sheet">✖️</button>
          </div>
          <form id="customer-form">
            <input
              class="field-input"
              id="cust-name-field"
              type="text"
              maxlength="60"
              placeholder="${esc(t("ask_customer_name").split("\n")[0])}"
              value="${esc(s.displayName || "")}"
              required
            />
            <input
              class="field-input"
              id="cust-phone-field"
              type="tel"
              placeholder="${esc(t("wa_phone_placeholder"))}"
              value="${esc(s.phone || "")}"
            />
            ${s.errorMsg ? `<div style="color:var(--danger);font-size:13px;margin-bottom:8px">${esc(s.errorMsg)}</div>` : ""}
            ${
              s.dupCustomer
                ? `
              <div style="display:grid;gap:8px;margin-bottom:10px">
                <button type="button" class="btn btn-outline btn-block" data-action="open-ledger" data-cid="${s.dupCustomer.id}">
                  ${esc(t("btn_dup_open_existing"))}
                </button>
                <button type="button" class="btn btn-primary btn-block" data-action="force-dup-customer">
                  ${esc(t("btn_dup_save_anyway"))}
                </button>
              </div>
            `
                : `<button class="btn btn-primary btn-block" type="submit" ${state.busy ? "disabled" : ""}>${esc(t("wa_btn_save"))}</button>`
            }
          </form>
        </div>
      </div>
    `;
  }

  if (s.kind === "ledger") {
    const lp = s.ledger;
    const c = lp.customer;
    const items = lp.items || [];
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-header">
            <h2 class="sheet-title">${c.is_linked ? "🟢" : "⚪"} ${esc(c.display_name)}</h2>
            <button class="pill-btn" data-action="close-sheet">✖️</button>
          </div>
          <div style="font-size:13px;color:var(--muted);margin-bottom:8px">
            📞 ${esc(c.phone || t("phone_none"))} · 📊 ${esc(lp.total_credit_etb)} / ${esc(lp.total_paid_etb)} ${cur}
          </div>
          <div style="margin-bottom:12px">${renderBalanceBadge(c.balance_type, c.balance_etb)}</div>

          <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:10px">
            <button class="btn btn-owed" data-action="open-entry" data-type="credit" data-cid="${c.id}">${esc(t("btn_cust_credit"))}</button>
            <button class="btn btn-paid" data-action="open-entry" data-type="payment" data-cid="${c.id}">${esc(t("btn_cust_payment"))}</button>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:14px">
            ${c.balance_santim > 0 ? `<button class="btn btn-sm btn-outline" data-action="remind-cust" data-cid="${c.id}">${esc(t("btn_cust_remind"))}</button>` : ""}
            <button class="btn btn-sm btn-outline" data-action="invite-qr" data-cid="${c.id}">${esc(t("btn_cust_link_qr"))}</button>
            <button class="btn btn-sm btn-outline" data-action="edit-cust" data-cid="${c.id}">${esc(t("btn_cust_edit"))}</button>
            <button class="btn btn-sm btn-danger" data-action="ask-delete-cust" data-cid="${c.id}">${esc(t("btn_cust_delete"))}</button>
          </div>

          ${
            items.length === 0
              ? `<div class="empty-box">${esc(t("customer_ledger_empty"))}</div>`
              : items
                  .map((it) => {
                    const stBadge =
                      it.confirmation_status === "confirmed"
                        ? " ✅"
                        : it.confirmation_status === "disputed"
                        ? " ⚠️"
                        : "";
                    const sign = it.entry_type === "credit" ? "➕" : "💵";
                    return `
                    <div class="list-card" style="align-items:flex-start">
                      <div style="flex:1">
                        <div style="font-weight:700;font-size:14px">
                          ${sign} ${esc(it.amount_etb)} ${cur}${stBadge}
                          <span style="font-weight:400;font-size:12px;color:var(--muted)"> · ${esc(it.date_label)}</span>
                        </div>
                        ${it.note ? `<div style="font-size:13px">${esc(it.note)}</div>` : ""}
                        <div style="margin-top:4px">${renderBalanceBadge(it.running_balance_type, it.running_balance_etb)}</div>
                      </div>
                      <div class="row-actions">
                        ${it.can_undo ? `<button class="btn btn-sm btn-outline" data-action="undo-entry" data-eid="${it.entry_id}" data-cid="${c.id}">↩️</button>` : ""}
                        ${it.can_void_dispute ? `<button class="btn btn-sm btn-danger" data-action="void-dispute" data-eid="${it.entry_id}" data-cid="${c.id}">🗑</button>` : ""}
                      </div>
                    </div>
                  `;
                  })
                  .join("")
          }
        </div>
      </div>
    `;
  }

  if (s.kind === "qr") {
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet" style="text-align:center">
          <div class="sheet-header">
            <h2 class="sheet-title">${esc(t("btn_cust_link_qr"))}</h2>
            <button class="pill-btn" data-action="close-sheet">✖️</button>
          </div>
          <img class="qr-img" src="${esc(s.qrDataUrl)}" alt="QR Code" />
          <div class="copy-box">${esc(s.forwardText)}</div>
          <button class="btn btn-primary btn-block" data-action="copy-text" data-text="${esc(s.forwardText)}">
            ${esc(t("wa_btn_copy"))}
          </button>
        </div>
      </div>
    `;
  }

  if (s.kind === "copy_modal") {
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-header">
            <h2 class="sheet-title">${esc(s.title || "📋")}</h2>
            <button class="pill-btn" data-action="close-sheet">✖️</button>
          </div>
          <div class="copy-box">${esc(s.copyText)}</div>
          <button class="btn btn-primary btn-block" data-action="copy-text" data-text="${esc(s.copyText)}">
            ${esc(t("wa_btn_copy"))}
          </button>
        </div>
      </div>
    `;
  }

  if (s.kind === "confirm_delete") {
    const c = s.customer;
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-header">
            <h2 class="sheet-title">⚠️</h2>
            <button class="pill-btn" data-action="close-sheet">✖️</button>
          </div>
          <p style="white-space:pre-line;font-size:14px">${esc(
            t("confirm_delete_customer", {
              name: c.display_name,
              balance_label: c.balance_type === "credit" ? t("label_credit_surplus") : t("label_owed"),
              balance_amount: c.balance_etb,
              currency: t("currency_etb"),
            })
          )}</p>
          <div style="display:grid;gap:8px;margin-top:12px">
            <button class="btn btn-danger btn-block" data-action="confirm-delete-yes" data-cid="${c.id}">
              ${esc(t("btn_confirm_delete_yes"))}
            </button>
            <button class="btn btn-outline btn-block" data-action="close-sheet">${esc(t("btn_cancel"))}</button>
          </div>
        </div>
      </div>
    `;
  }

  if (s.kind === "rename_shop") {
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-header">
            <h2 class="sheet-title">${esc(t("btn_rename_shop"))}</h2>
            <button class="pill-btn" data-action="close-sheet">✖️</button>
          </div>
          <form id="rename-shop-form">
            <input class="field-input" id="rename-shop-input" type="text" maxlength="60" value="${esc(state.shop.name)}" required />
            <button class="btn btn-primary btn-block" type="submit">${esc(t("wa_btn_save"))}</button>
          </form>
        </div>
      </div>
    `;
  }

  if (s.kind === "my_tab_detail") {
    const td = s.tabData;
    const c = td.customer;
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-header">
            <h2 class="sheet-title">🏪 ${esc(td.shop_name)}</h2>
            <button class="pill-btn" data-action="close-sheet">✖️</button>
          </div>
          <div style="margin-bottom:12px">${renderBalanceBadge(c.balance_type, c.balance_etb)}</div>
          ${
            td.items.length === 0
              ? `<div class="empty-box">${esc(t("customer_ledger_empty"))}</div>`
              : td.items
                  .map((it) => {
                    const stBadge =
                      it.confirmation_status === "confirmed"
                        ? " ✅"
                        : it.confirmation_status === "disputed"
                        ? " ⚠️"
                        : "";
                    return `
                    <div class="list-card" style="flex-direction:column;align-items:stretch">
                      <div style="display:flex;justify-content:space-between;align-items:center">
                        <strong>${it.entry_type === "credit" ? "➕" : "💵"} ${esc(it.amount_etb)} ${cur}${stBadge}</strong>
                        <span style="font-size:12px;color:var(--muted)">${esc(it.date_label)}</span>
                      </div>
                      ${it.note ? `<div style="font-size:13px;margin-top:2px">${esc(it.note)}</div>` : ""}
                      ${
                        it.confirmation_status === "pending"
                          ? `
                        <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:8px">
                          <button class="btn btn-sm btn-paid" data-action="respond-entry" data-eid="${it.entry_id}" data-decision="confirmed" data-cid="${c.id}">
                            ${esc(t("btn_entry_correct"))}
                          </button>
                          <button class="btn btn-sm btn-danger" data-action="respond-entry" data-eid="${it.entry_id}" data-decision="disputed" data-cid="${c.id}">
                            ${esc(t("btn_entry_wrong"))}
                          </button>
                        </div>
                      `
                          : ""
                      }
                    </div>
                  `;
                  })
                  .join("")
          }
          <button class="btn btn-danger btn-block" style="margin-top:12px" data-action="self-unlink" data-cid="${c.id}">
            ${esc(t("btn_unlink_self"))}
          </button>
        </div>
      </div>
    `;
  }

  return "";
}

function renderApp() {
  renderOfflineBanner();
  const app = document.getElementById("app");
  if (!state.locales) return;

  if (state.mode === "onboarding") {
    app.innerHTML = renderOnboardingView();
    return;
  }

  if (state.mode === "customer") {
    app.innerHTML = renderCustomerMyTabsMode() + renderSheet();
    return;
  }

  // Owner Mode
  const tabsSwitchBtn =
    state.linkedTabs.length > 0
      ? `<button class="pill-btn" data-action="switch-mode" data-mode="customer">${esc(t("wa_switch_to_my_tabs"))}</button>`
      : "";

  let tabBody = "";
  if (state.activeTab === "home") tabBody = renderOwnerHomeTab();
  else if (state.activeTab === "owes") tabBody = renderOwnerOwesTab();
  else if (state.activeTab === "customers") tabBody = renderOwnerCustomersTab();
  else tabBody = renderOwnerSettingsTab();

  app.innerHTML = `
    <div class="topbar">
      <div>
        <h1 class="topbar-title">🏪 ${esc(state.shop.name)}</h1>
        <div class="topbar-sub">${esc(state.summary ? state.summary.date_label : "")}</div>
      </div>
      ${tabsSwitchBtn}
    </div>
    <div class="container">${tabBody}</div>
    <nav class="bottom-nav">
      <button class="${state.activeTab === "home" ? "active" : ""}" data-action="nav-tab" data-tab="home">
        <span class="nav-icon">🏠</span><span>${esc(t("wa_tab_home"))}</span>
      </button>
      <button class="${state.activeTab === "owes" ? "active" : ""}" data-action="nav-tab" data-tab="owes">
        <span class="nav-icon">📋</span><span>${esc(t("wa_tab_owes"))}</span>
      </button>
      <button class="${state.activeTab === "customers" ? "active" : ""}" data-action="nav-tab" data-tab="customers">
        <span class="nav-icon">👥</span><span>${esc(t("wa_tab_customers"))}</span>
      </button>
      <button class="${state.activeTab === "settings" ? "active" : ""}" data-action="nav-tab" data-tab="settings">
        <span class="nav-icon">⚙️</span><span>${esc(t("wa_tab_settings"))}</span>
      </button>
    </nav>
    ${renderSheet()}
  `;
}

async function openCustomerLedger(cid) {
  const res = await apiFetch(`/api/customers/${cid}/ledger`);
  if (res.ok) {
    state.sheet = { kind: "ledger", ledger: res.data };
    renderApp();
  }
}

async function submitEntry({ confirmOverpayment = false } = {}) {
  const s = state.sheet;
  if (!s) return;
  const calc = evaluateEtbSum(s.amountRaw || "");
  if (!calc.ok) {
    s.errorMsg = t(calc.errorKey);
    renderApp();
    return;
  }

  state.busy = true;
  renderApp();
  const res = await apiFetch("/api/entries", {
    method: "POST",
    body: JSON.stringify({
      customer_id: s.customer.id,
      entry_type: s.entryType,
      amount: calc.plainAmount,
      note: s.noteRaw || null,
      confirm_overpayment: confirmOverpayment,
      idempotency_key: s.nonce,
    }),
  });
  state.busy = false;

  if (res.status === 409 && res.data.code === "OVERPAYMENT_CONFIRM_REQUIRED") {
    state.sheet = {
      kind: "overpay_confirm",
      customer: s.customer,
      entryType: s.entryType,
      amountRaw: calc.plainAmount,
      noteRaw: s.noteRaw,
      nonce: s.nonce,
      owedEtb: res.data.owed_etb,
      paidEtb: res.data.paid_etb,
      surplusEtb: res.data.surplus_etb,
    };
    renderApp();
    return;
  }

  if (!res.ok) {
    s.errorMsg = res.data.message || t("err_amount_invalid");
    renderApp();
    return;
  }

  haptic("medium");
  const savedCustomer = res.data.customer;
  await refreshBootstrap();
  if (!savedCustomer.is_linked && res.data.share_text) {
    state.sheet = {
      kind: "copy_modal",
      title: "✅",
      copyText: res.data.share_text,
    };
    renderApp();
  } else {
    state.sheet = null;
    await openCustomerLedger(savedCustomer.id);
  }
}

document.addEventListener("input", (ev) => {
  const target = ev.target;
  if (target.id === "cust-search-input") {
    state.searchQuery = target.value;
    const pos = target.selectionStart;
    renderApp();
    const nextInput = document.getElementById("cust-search-input");
    if (nextInput) {
      nextInput.focus();
      nextInput.setSelectionRange(pos, pos);
    }
  } else if (target.id === "entry-amount-input" && state.sheet) {
    state.sheet.amountRaw = target.value;
    state.sheet.errorMsg = "";
  } else if (target.id === "entry-note-input" && state.sheet) {
    state.sheet.noteRaw = target.value;
  }
});

document.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const id = ev.target.id;

  if (id === "onboarding-form") {
    const consent = document.getElementById("ob-consent").checked;
    const shopName = document.getElementById("ob-shop-name").value;
    state.busy = true;
    const res = await apiFetch("/api/onboarding", {
      method: "POST",
      body: JSON.stringify({
        language: state.lang,
        accept_privacy: consent,
        shop_name: shopName,
      }),
    });
    state.busy = false;
    if (!res.ok) {
      showToast(res.data.message || "Error");
      return;
    }
    state.mode = "owner";
    await refreshBootstrap();
  } else if (id === "entry-form") {
    state.sheet.amountRaw = document.getElementById("entry-amount-input").value;
    state.sheet.noteRaw = document.getElementById("entry-note-input").value;
    await submitEntry({ confirmOverpayment: false });
  } else if (id === "customer-form" && state.sheet) {
    const displayName = document.getElementById("cust-name-field").value;
    const phone = document.getElementById("cust-phone-field").value;
    state.sheet.displayName = displayName;
    state.sheet.phone = phone;

    const isEdit = state.sheet.kind === "edit_customer";
    const url = isEdit ? `/api/customers/${state.sheet.customerId}` : "/api/customers";
    const method = isEdit ? "PATCH" : "POST";

    const res = await apiFetch(url, {
      method,
      body: JSON.stringify({ display_name: displayName, phone }),
    });
    if (res.status === 409 && res.data.code === "DUPLICATE_NAME") {
      state.sheet.errorMsg = res.data.message;
      state.sheet.dupCustomer = res.data.existing_customer;
      renderApp();
      return;
    }
    if (!res.ok) {
      state.sheet.errorMsg = res.data.message;
      renderApp();
      return;
    }
    const cid = res.data.customer.id;
    state.sheet = null;
    await refreshBootstrap();
    await openCustomerLedger(cid);
  } else if (id === "rename-shop-form") {
    const newName = document.getElementById("rename-shop-input").value;
    const res = await apiFetch("/api/settings", {
      method: "POST",
      body: JSON.stringify({ shop_name: newName }),
    });
    if (!res.ok) {
      showToast(res.data.message);
      return;
    }
    state.sheet = null;
    await refreshBootstrap();
  }
});

document.addEventListener("click", async (ev) => {
  const btn = ev.target.closest("[data-action]");
  if (!btn) return;
  const action = btn.dataset.action;

  if (action === "backdrop-close" && ev.target !== btn) return;
  if (action === "backdrop-close" || action === "close-sheet") {
    state.sheet = null;
    renderApp();
    return;
  }
  if (action === "close-webapp") {
    if (tg) tg.close();
    return;
  }
  if (action === "ob-lang") {
    state.lang = btn.dataset.lang;
    renderApp();
    return;
  }
  if (action === "switch-mode") {
    state.mode = btn.dataset.mode;
    state.sheet = null;
    renderApp();
    return;
  }
  if (action === "nav-tab") {
    state.activeTab = btn.dataset.tab;
    if (state.activeTab === "owes") await loadWhoOwes(state.owesSort);
    else renderApp();
    return;
  }
  if (action === "sort-owes") {
    await loadWhoOwes(btn.dataset.sort);
    return;
  }
  if (action === "open-add-customer") {
    state.sheet = { kind: "add_customer", displayName: "", phone: "" };
    renderApp();
    return;
  }
  if (action === "force-dup-customer" && state.sheet) {
    const res = await apiFetch("/api/customers", {
      method: "POST",
      body: JSON.stringify({
        display_name: state.sheet.displayName,
        phone: state.sheet.phone,
        force_duplicate: true,
      }),
    });
    if (res.ok) {
      const cid = res.data.customer.id;
      state.sheet = null;
      await refreshBootstrap();
      await openCustomerLedger(cid);
    }
    return;
  }
  if (action === "open-ledger") {
    await openCustomerLedger(Number(btn.dataset.cid));
    return;
  }
  if (action === "open-entry") {
    const cid = Number(btn.dataset.cid);
    const c =
      state.customers.find((x) => x.id === cid) ||
      (state.sheet && state.sheet.ledger && state.sheet.ledger.customer);
    if (!c) return;
    state.sheet = {
      kind: "entry",
      customer: c,
      entryType: btn.dataset.type,
      amountRaw: "",
      noteRaw: "",
      nonce: randomNonce(),
    };
    renderApp();
    return;
  }
  if (action === "append-plus" && state.sheet) {
    const inp = document.getElementById("entry-amount-input");
    const curVal = inp ? inp.value.trim() : state.sheet.amountRaw || "";
    if (curVal && !curVal.endsWith("+")) {
      state.sheet.amountRaw = `${curVal}+`;
      renderApp();
      const next = document.getElementById("entry-amount-input");
      if (next) next.focus();
    }
    return;
  }
  if (action === "fill-full-pay" && state.sheet) {
    state.sheet.amountRaw = btn.dataset.amount;
    await submitEntry({ confirmOverpayment: false });
    return;
  }
  if (action === "confirm-overpay-submit") {
    await submitEntry({ confirmOverpayment: true });
    return;
  }
  if (action === "undo-entry") {
    const res = await apiFetch(`/api/entries/${btn.dataset.eid}/undo`, { method: "POST" });
    if (!res.ok) {
      showToast(res.data.message);
      return;
    }
    await refreshBootstrap();
    await openCustomerLedger(Number(btn.dataset.cid));
    return;
  }
  if (action === "void-dispute") {
    const res = await apiFetch(`/api/entries/${btn.dataset.eid}/void-dispute`, {
      method: "POST",
    });
    if (!res.ok) {
      showToast(res.data.message);
      return;
    }
    await refreshBootstrap();
    await openCustomerLedger(Number(btn.dataset.cid));
    return;
  }
  if (action === "invite-qr") {
    const res = await apiFetch(`/api/customers/${btn.dataset.cid}/invite`, {
      method: "POST",
    });
    if (res.ok) {
      state.sheet = {
        kind: "qr",
        qrDataUrl: res.data.qr_data_url,
        forwardText: res.data.forward_text,
      };
      renderApp();
    }
    return;
  }
  if (action === "remind-cust") {
    const res = await apiFetch(`/api/customers/${btn.dataset.cid}/remind`, {
      method: "POST",
    });
    if (!res.ok) {
      showToast(res.data.message);
      return;
    }
    if (res.data.delivery === "sent_telegram") {
      showToast(res.data.message);
    } else if (res.data.copy_text) {
      state.sheet = {
        kind: "copy_modal",
        title: t("btn_cust_remind"),
        copyText: res.data.copy_text,
      };
      renderApp();
    }
    return;
  }
  if (action === "copy-text") {
    await copyToClipboard(btn.dataset.text || "");
    return;
  }
  if (action === "edit-cust" && state.sheet && state.sheet.ledger) {
    const c = state.sheet.ledger.customer;
    state.sheet = {
      kind: "edit_customer",
      customerId: c.id,
      displayName: c.display_name,
      phone: c.phone || "",
    };
    renderApp();
    return;
  }
  if (action === "ask-delete-cust" && state.sheet && state.sheet.ledger) {
    state.sheet = { kind: "confirm_delete", customer: state.sheet.ledger.customer };
    renderApp();
    return;
  }
  if (action === "confirm-delete-yes") {
    const res = await apiFetch(`/api/customers/${btn.dataset.cid}`, {
      method: "DELETE",
    });
    if (res.ok) {
      state.sheet = null;
      await refreshBootstrap();
    }
    return;
  }
  if (action === "toggle-lang") {
    const nextLang = state.lang === "am" ? "en" : "am";
    await apiFetch("/api/settings", {
      method: "POST",
      body: JSON.stringify({ language: nextLang }),
    });
    await refreshBootstrap();
    return;
  }
  if (action === "toggle-summary") {
    await apiFetch("/api/settings", {
      method: "POST",
      body: JSON.stringify({ toggle_daily_summary: true }),
    });
    await refreshBootstrap();
    return;
  }
  if (action === "open-rename-shop") {
    state.sheet = { kind: "rename_shop" };
    renderApp();
    return;
  }
  if (action === "open-my-tab") {
    const res = await apiFetch(`/api/my-tabs/${btn.dataset.cid}`);
    if (res.ok) {
      state.sheet = { kind: "my_tab_detail", tabData: res.data };
      renderApp();
    }
    return;
  }
  if (action === "respond-entry") {
    const res = await apiFetch(`/api/my-tabs/entries/${btn.dataset.eid}/respond`, {
      method: "POST",
      body: JSON.stringify({ decision: btn.dataset.decision }),
    });
    if (res.ok) {
      const tabRes = await apiFetch(`/api/my-tabs/${btn.dataset.cid}`);
      if (tabRes.ok) {
        state.sheet = { kind: "my_tab_detail", tabData: tabRes.data };
        renderApp();
      }
    } else {
      showToast(res.data.message);
    }
    return;
  }
  if (action === "self-unlink") {
    const res = await apiFetch(`/api/my-tabs/${btn.dataset.cid}/unlink`, {
      method: "POST",
    });
    if (res.ok) {
      state.sheet = null;
      await refreshBootstrap();
    }
  }
});

window.addEventListener("offline", () => {
  state.offline = true;
  renderOfflineBanner();
});
window.addEventListener("online", () => {
  state.offline = false;
  renderOfflineBanner();
});

refreshBootstrap();
