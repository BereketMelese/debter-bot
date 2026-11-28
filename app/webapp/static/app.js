import { evaluateEtbSum } from "./calc.js";
import { avatarInitial, svgIcon } from "./icons.js";

const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
if (tg) {
  tg.ready();
  tg.expand();
  try {
    if (tg.setHeaderColor) tg.setHeaderColor("#ffffff");
    if (tg.setBackgroundColor) tg.setBackgroundColor("#f5f7f9");
  } catch (_) {}
}

const state = {
  offline: !navigator.onLine,
  lang: "am",
  locales: null,
  user: null,
  shop: null,
  shopRole: null, // "owner" | "helper" | null
  helpers: [],
  summary: null,
  insights: null,
  customers: [],
  linkedTabs: [],
  mode: "owner", // "owner" | "customer" | "onboarding"
  activeTab: "home", // "home" | "history" | "owes" | "customers" | "settings"
  searchQuery: "",
  owesSort: "amount",
  owesData: null,
  // Dedicated Shop History state
  historyFilter: "all", // "all" | "credit" | "payment" | "disputed"
  historyQuery: "",
  historyPage: 0,
  historyData: null,
  // Dedicated Full-Page Customer Detail & Itemized History state
  customerDetail: null, // { data, filter: "all"|"credit"|"payment", page: 0 }
  customerTabDetail: null, // { tabData, filter: "all"|"credit"|"payment" }
  sheet: null, // modal drawer for quick entry / add-edit / QR / confirm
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

const UI_EMOJI_RE = /[\p{Extended_Pictographic}\uFE0F\u200D\u20E3]/gu;

function stripUiEmojis(text) {
  return String(text)
    .replace(UI_EMOJI_RE, "")
    .replace(/\(\s*\)/g, "")
    .split("\n")
    .map((line) => line.replace(/[ \t]{2,}/g, " ").trim())
    .join("\n");
}

function t(key, vars = {}) {
  const dict = (state.locales && state.locales[state.lang]) || {};
  let tpl = dict[key] || key;
  for (const [k, v] of Object.entries(vars)) {
    tpl = tpl.replaceAll(`{${k}}`, String(v ?? ""));
  }
  return stripUiEmojis(tpl);
}

function haptic(type = "light") {
  try {
    if (tg && tg.HapticFeedback) tg.HapticFeedback.impactOccurred(type);
  } catch (_) {}
}

function syncTelegramBackButton() {
  if (!tg || !tg.BackButton) return;
  try {
    if (state.customerDetail || state.customerTabDetail || state.sheet) {
      tg.BackButton.show();
    } else {
      tg.BackButton.hide();
    }
  } catch (_) {}
}

if (tg && tg.BackButton) {
  try {
    tg.BackButton.onClick(() => {
      if (state.sheet) {
        state.sheet = null;
        renderApp();
      } else if (state.customerDetail) {
        state.customerDetail = null;
        renderApp();
      } else if (state.customerTabDetail) {
        state.customerTabDetail = null;
        renderApp();
      }
    });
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
  return `<span class="badge paid">${esc(t("wa_settled_zero"))} (0)</span>`;
}

function renderStatusBadge(confStatus) {
  if (confStatus === "confirmed") {
    return `<span class="badge paid">${svgIcon("check", "icon-xs")} ${esc(t("wa_status_confirmed"))}</span>`;
  }
  if (confStatus === "disputed") {
    return `<span class="badge warn">${svgIcon("alertTriangle", "icon-xs")} ${esc(t("wa_status_disputed"))}</span>`;
  }
  if (confStatus === "pending") {
    return `<span class="badge neutral">${svgIcon("clock", "icon-xs")} ${esc(t("wa_status_pending"))}</span>`;
  }
  return `<span class="badge neutral">${esc(t("wa_status_unlinked"))}</span>`;
}

function renderAvatar(name, isLinked = false, small = false) {
  const cls = small ? "avatar avatar-sm" : "avatar";
  const dot = isLinked ? '<span class="avatar-dot"></span>' : "";
  return `<span class="${cls}">${esc(avatarInitial(name))}${dot}</span>`;
}

function renderTxIcon(entryType, isOpeningBalance = false) {
  if (isOpeningBalance) {
    return `<span class="tx-icon tx-icon-opening">${svgIcon("bookOpen", "icon-sm")}</span>`;
  }
  if (entryType === "credit") {
    return `<span class="tx-icon tx-icon-debt">${svgIcon("plus", "icon-sm")}</span>`;
  }
  return `<span class="tx-icon tx-icon-paid">${svgIcon("check", "icon-sm")}</span>`;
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
    : "ኢንተርኔት ተቋርጧል — ወደ ቻት ይመለሱ / Offline — use chat";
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
  state.shopRole = d.shop_role || null;
  state.helpers = d.helpers || [];
  state.summary = d.summary;
  state.insights = d.insights;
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

async function loadShopHistory({
  filter = state.historyFilter,
  query = state.historyQuery,
  page = 0,
} = {}) {
  state.historyFilter = filter;
  state.historyQuery = query;
  state.historyPage = page;
  const qs = new URLSearchParams({
    type: filter,
    q: query,
    page: String(page),
  });
  const res = await apiFetch(`/api/history?${qs.toString()}`);
  if (res.ok) {
    state.historyData = res.data;
    renderApp();
  }
}

async function openCustomerDetailPage(cid, filter = "all", page = 0) {
  const qs = new URLSearchParams({
    filter,
    page: String(page),
  });
  const res = await apiFetch(`/api/customers/${cid}/ledger?${qs.toString()}`);
  if (res.ok) {
    state.customerDetail = {
      cid,
      filter,
      page,
      data: res.data,
    };
    renderApp();
  }
}

function renderNonTelegramNotice() {
  const app = document.getElementById("app");
  app.innerHTML = `
    <div class="container" style="padding-top:36px">
      <div class="empty-box">
        <div class="empty-state-icon">${svgIcon("bookOpen", "icon-lg")}</div>
        <strong style="color:#0f172a;font-size:16px">ደብተር Bot — Telegram Mini App</strong>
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
  return state.customers.filter(
    (c) =>
      c.display_name.toLowerCase().includes(q) ||
      (c.phone && c.phone.includes(q))
  );
}

function renderOnboardingView() {
  const langBtn =
    state.lang === "am"
      ? `<button class="pill-btn" data-action="ob-lang" data-lang="en">${svgIcon("globe", "icon-sm")} English</button>`
      : `<button class="pill-btn" data-action="ob-lang" data-lang="am">${svgIcon("globe", "icon-sm")} አማርኛ</button>`;
  const backTabsBtn =
    state.linkedTabs.length > 0
      ? `<button class="pill-btn" data-action="switch-mode" data-mode="customer">${esc(t("wa_switch_to_my_tabs"))}</button>`
      : "";

  return `
    <div class="topbar">
      <h1 class="topbar-title">${svgIcon("bookOpen")} ደብተር Bot</h1>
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

/* =========================================================================
 * SCREEN 3: CUSTOMER DETAILS & COMPLETE ITEMIZED LEDGER (NO H-SCROLL)
 * ========================================================================= */
function renderCustomerDetailPage() {
  const cd = state.customerDetail;
  const lp = cd.data;
  const c = lp.customer;
  const cur = esc(t("currency_etb"));
  const items = lp.items || [];
  const isOwner = state.shopRole === "owner";
  const ownerEditBtns = isOwner
    ? `
      <div class="topbar-actions">
        <button class="icon-btn" data-action="edit-cust" data-cid="${c.id}" aria-label="${esc(t("btn_cust_edit"))}">${svgIcon("edit")}</button>
        <button class="icon-btn icon-btn-danger" data-action="ask-delete-cust" data-cid="${c.id}" aria-label="${esc(t("btn_cust_delete"))}">${svgIcon("trash")}</button>
      </div>
    `
    : "";
  const canShowQrBtn = isOwner || !c.is_linked;

  return `
    <div class="topbar">
      <div class="topbar-left">
        <button class="icon-btn" data-action="close-customer-detail" aria-label="${esc(t("btn_cancel"))}">${svgIcon("chevronLeft")}</button>
        ${renderAvatar(c.display_name, c.is_linked, true)}
        <div class="topbar-title-wrap">
          <h1 class="topbar-title">${esc(c.display_name)}</h1>
          <div class="topbar-sub">
            ${c.phone ? `<a href="tel:${esc(c.phone)}">${esc(c.phone)}</a>` : esc(t("phone_none"))}
          </div>
        </div>
      </div>
      ${ownerEditBtns}
    </div>

    <div class="container">
      <div class="stat-strip">
        <div class="kpi-card">
          <div class="kpi-label">${esc(t("wa_cust_total_taken"))}</div>
          <div class="kpi-val owed">${esc(lp.total_credit_etb)}</div>
          <div class="kpi-sub">${esc(t("wa_kpi_tx_count", { count: lp.credit_entries_count }))}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">${esc(t("wa_cust_total_paid"))}</div>
          <div class="kpi-val paid">${esc(lp.total_paid_etb)}</div>
          <div class="kpi-sub">${esc(t("wa_kpi_tx_count", { count: lp.payment_entries_count }))}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">${esc(t("wa_cust_current_bal"))}</div>
          <div class="kpi-val ${c.balance_type === "owed" ? "owed" : c.balance_type === "credit" ? "surplus" : "paid"}">
            ${esc(c.balance_etb)} ${cur}
          </div>
          <div class="kpi-sub">
            ${
              c.balance_type === "owed"
                ? `${esc(t("label_owed"))} · ${esc(formatAge(c.days_overdue))}`
                : c.balance_type === "credit"
                ? esc(t("label_credit_surplus"))
                : esc(t("wa_settled_zero"))
            }
          </div>
        </div>
      </div>

      <div class="quick-actions-grid">
        <button class="btn btn-lg btn-debt" data-action="open-entry" data-type="credit" data-cid="${c.id}">
          ${svgIcon("plus")} <span>${esc(t("btn_cust_credit"))}</span>
        </button>
        <button class="btn btn-lg btn-paid" data-action="open-entry" data-type="payment" data-cid="${c.id}">
          ${svgIcon("check")} <span>${esc(t("btn_cust_payment"))}</span>
        </button>
      </div>

      ${
        c.balance_santim > 0 || canShowQrBtn
          ? `
        <div class="row-inline stack-sm" style="grid-template-columns:${c.balance_santim > 0 && canShowQrBtn ? "1fr 1fr" : "1fr"};margin-bottom:16px">
          ${
            c.balance_santim > 0
              ? `<button class="btn btn-sm btn-secondary" data-action="remind-cust" data-cid="${c.id}">${svgIcon("bell", "icon-sm")} ${esc(t("btn_cust_remind"))}</button>`
              : ""
          }
          ${
            canShowQrBtn
              ? `<button class="btn btn-sm btn-secondary" data-action="invite-qr" data-cid="${c.id}">${svgIcon("qr", "icon-sm")} ${esc(c.is_linked ? t("btn_cust_linked_manage") : t("btn_cust_link_qr"))}</button>`
              : ""
          }
        </div>
      `
          : ""
      }

      <div class="filter-pills">
        <button class="chip ${cd.filter === "all" ? "active" : ""}" data-action="cust-filter" data-filter="all">
          ${esc(t("wa_filter_all"))} (${lp.credit_entries_count + lp.payment_entries_count})
        </button>
        <button class="chip ${cd.filter === "credit" ? "active" : ""}" data-action="cust-filter" data-filter="credit">
          ${esc(t("wa_filter_items_taken"))} (${lp.credit_entries_count})
        </button>
        <button class="chip ${cd.filter === "payment" ? "active" : ""}" data-action="cust-filter" data-filter="payment">
          ${esc(t("wa_filter_payments_made"))} (${lp.payment_entries_count})
        </button>
      </div>

      <div class="card">
        <div class="card-header">
          <h2 class="card-title">${esc(t("wa_cust_records_title", { count: lp.total_entries }))}</h2>
        </div>
        ${
          items.length === 0
            ? `<div class="empty-state">${esc(t("customer_ledger_empty"))}</div>`
            : `
            <div class="row-list">
              ${items
                .map((it) => {
                  const isCredit = it.entry_type === "credit";
                  const isOb = Boolean(it.is_opening_balance);
                  const amtCls = isCredit ? "text-debt" : "text-paid";
                  const amtPrefix = isCredit ? "+" : "−";
                  const runPrefix =
                    it.running_balance_type === "owed"
                      ? t("label_owed")
                      : it.running_balance_type === "credit"
                      ? t("label_credit_surplus")
                      : t("wa_settled_zero");
                  const desc = it.note
                    ? esc(it.note)
                    : esc(
                        isOb
                          ? t("note_opening_balance")
                          : isCredit
                          ? t("wa_default_credit_item")
                          : t("wa_default_payment_item")
                      );
                  const obBadge = isOb
                    ? `<span class="badge opening">${esc(t("note_opening_balance"))}</span>`
                    : "";
                  const byTag = it.recorded_by_name
                    ? `<span>${esc(t("recorded_by_helper_tag", { name: it.recorded_by_name }))}</span>`
                    : "";
                  return `
                    <div class="tx-row">
                      ${renderTxIcon(it.entry_type, isOb)}
                      <div class="row-main">
                        <div class="row-title">${desc}</div>
                        <div class="row-subtitle">
                          <span>${esc(it.date_label)} · ${esc(it.time_label || "")}</span>
                          ${obBadge}
                          ${byTag}
                        </div>
                      </div>
                      <div class="row-end">
                        <div class="row-amount ${amtCls}">${amtPrefix}${esc(it.amount_etb)} ${cur}</div>
                        <div class="row-balance-sub">${esc(runPrefix)} ${esc(it.running_balance_etb)}</div>
                        <div class="row-inline">
                          ${renderStatusBadge(it.confirmation_status)}
                          ${
                            it.can_undo
                              ? `<button class="btn btn-sm btn-secondary" data-action="undo-entry" data-eid="${it.entry_id}" data-cid="${c.id}" aria-label="${esc(t("btn_undo_entry"))}">${svgIcon("undo", "icon-sm")}</button>`
                              : ""
                          }
                          ${
                            it.can_void_dispute
                              ? `<button class="btn btn-sm btn-danger" data-action="void-dispute" data-eid="${it.entry_id}" data-cid="${c.id}" aria-label="${esc(t("btn_void_disputed_entry"))}">${svgIcon("trash", "icon-sm")}</button>`
                              : ""
                          }
                        </div>
                      </div>
                    </div>
                  `;
                })
                .join("")}
            </div>
          `
        }
      </div>
    </div>
  `;
}

/* =========================================================================
 * SCREEN 1: SHOP DASHBOARD (CALM BALANCE + 2 ACTIONS + LATEST 5 TX)
 * ========================================================================= */
function renderOwnerDashboardTab() {
  const s = state.summary || {
    credit_today_etb: "0",
    credit_count: 0,
    payments_today_etb: "0",
    payment_count: 0,
    total_outstanding_etb: "0",
    debtors_count: 0,
  };
  const ins = state.insights || {
    total_customers: state.customers.length,
    disputed_entries_count: 0,
    recent_entries: [],
  };
  const cur = esc(t("currency_etb"));

  const disputeAlert =
    ins.disputed_entries_count > 0
      ? `
      <div class="alert-banner" data-action="jump-disputed">
        <span class="row-inline">${svgIcon("alertTriangle", "icon-sm")} ${esc(t("wa_kpi_disputes"))}: ${ins.disputed_entries_count}</span>
        <span>${esc(t("wa_view_all"))}</span>
      </div>
    `
      : "";

  const onboardingTipBanner =
    ins.total_customers === 0
      ? `<div class="alert-banner alert-info">${esc(t("wa_onboarding_tip"))}</div>`
      : "";

  const latestFive = (ins.recent_entries || []).slice(0, 5);

  return `
    ${disputeAlert}
    ${onboardingTipBanner}

    <div class="balance-card">
      <div class="row-between">
        <div>
          <div class="balance-card-label">${esc(t("wa_kpi_total_owed"))}</div>
          <div class="balance-card-amount">${esc(s.total_outstanding_etb)} ${cur}</div>
          <div class="balance-card-sub">${esc(t("wa_kpi_debtors_sub", { count: s.debtors_count }))}</div>
        </div>
        <button class="chip" data-action="open-add-customer">${svgIcon("userPlus", "icon-sm")} ${esc(t("btn_add_customer"))}</button>
      </div>
      <div class="balance-card-metrics">
        <div class="clickable" data-action="jump-history" data-filter="credit">
          <div class="balance-metric-label">${esc(t("wa_kpi_today_credit"))}</div>
          <div class="balance-metric-val">+${esc(s.credit_today_etb)} ${cur}</div>
        </div>
        <div class="clickable" data-action="jump-history" data-filter="payment">
          <div class="balance-metric-label">${esc(t("wa_kpi_today_paid"))}</div>
          <div class="balance-metric-val">−${esc(s.payments_today_etb)} ${cur}</div>
        </div>
      </div>
    </div>

    <div class="quick-actions-grid">
      <button class="btn btn-lg btn-debt" data-action="open-quick-picker" data-type="credit">
        ${svgIcon("plus")} <span>${esc(t("btn_record_credit"))}</span>
      </button>
      <button class="btn btn-lg btn-paid" data-action="open-quick-picker" data-type="payment">
        ${svgIcon("check")} <span>${esc(t("btn_record_payment"))}</span>
      </button>
    </div>

    <div class="card">
      <div class="card-header">
        <h2 class="card-title">${svgIcon("clock", "icon-sm")} ${esc(t("wa_recent_tx_title"))}</h2>
        <button class="link-btn" data-action="nav-tab" data-tab="history">${esc(t("wa_view_all"))} ${svgIcon("chevronRight", "icon-sm")}</button>
      </div>
      ${
        latestFive.length === 0
          ? `<div class="empty-state">${esc(t("customer_ledger_empty"))}</div>`
          : renderShopHistoryListHtml(latestFive)
      }
    </div>
  `;
}

function renderShopHistoryListHtml(rows) {
  const cur = esc(t("currency_etb"));
  return `
    <div class="row-list">
      ${rows
        .map((r) => {
          const isCr = r.entry_type === "credit";
          const isOb = Boolean(r.is_opening_balance);
          const itemDesc = r.note
            ? esc(r.note)
            : esc(
                isOb
                  ? t("note_opening_balance")
                  : isCr
                  ? t("wa_default_credit_item")
                  : t("wa_default_payment_item")
              );
          const obBadge = isOb
            ? `<span class="badge opening">${esc(t("note_opening_balance"))}</span>`
            : "";
          const byTag = r.recorded_by_name
            ? `<span>${esc(t("recorded_by_helper_tag", { name: r.recorded_by_name }))}</span>`
            : "";
          return `
            <div class="tx-row clickable" data-action="open-ledger" data-cid="${r.customer_id}">
              ${renderTxIcon(r.entry_type, isOb)}
              <div class="row-main">
                <div class="row-title">${esc(r.customer_name)}</div>
                <div class="row-subtitle">
                  <span>${itemDesc}</span>
                  <span>· ${esc(r.date_label)} ${esc(r.time_label || "")}</span>
                  ${obBadge}
                  ${byTag}
                </div>
              </div>
              <div class="row-end">
                <div class="row-amount ${isCr ? "text-debt" : "text-paid"}">${isCr ? "+" : "−"}${esc(r.amount_etb)} ${cur}</div>
                ${renderStatusBadge(r.confirmation_status)}
              </div>
            </div>
          `;
        })
        .join("")}
    </div>
  `;
}

/* =========================================================================
 * SCREEN 5: TRANSACTION HISTORY (SEARCHABLE, ZERO HORIZONTAL SCROLL)
 * ========================================================================= */
function renderOwnerHistoryTab() {
  const hd = state.historyData || {
    total_entries: 0,
    filtered_credit_etb: "0",
    filtered_paid_etb: "0",
    page: 0,
    total_pages: 1,
    items: [],
  };

  return `
    <div class="search-wrap" style="margin-bottom:12px">
      ${svgIcon("search", "icon-sm")}
      <input
        class="search-box"
        id="history-search-input"
        type="search"
        placeholder="${esc(t("wa_history_search_placeholder"))}"
        value="${esc(state.historyQuery)}"
      />
    </div>

    <div class="filter-pills">
      <button class="chip ${state.historyFilter === "all" ? "active" : ""}" data-action="hist-filter" data-filter="all">
        ${esc(t("wa_filter_all"))}
      </button>
      <button class="chip ${state.historyFilter === "credit" ? "active" : ""}" data-action="hist-filter" data-filter="credit">
        ${esc(t("wa_filter_credit"))}
      </button>
      <button class="chip ${state.historyFilter === "payment" ? "active" : ""}" data-action="hist-filter" data-filter="payment">
        ${esc(t("wa_filter_payment"))}
      </button>
      <button class="chip ${state.historyFilter === "disputed" ? "active" : ""}" data-action="hist-filter" data-filter="disputed">
        ${esc(t("wa_filter_disputed"))}
      </button>
    </div>

    <div class="card">
      <div class="card-header">
        <span class="text-muted" style="font-size:12px;font-weight:700">
          ${esc(
            t("wa_history_summary", {
              count: hd.total_entries,
              credit: hd.filtered_credit_etb,
              paid: hd.filtered_paid_etb,
              currency: t("currency_etb"),
            })
          )}
        </span>
      </div>
      ${
        hd.items.length === 0
          ? `<div class="empty-state">${esc(t("customer_ledger_empty"))}</div>`
          : renderShopHistoryListHtml(hd.items)
      }
      ${
        hd.total_pages > 1
          ? `
        <div class="pagination-bar">
          <button class="chip" data-action="hist-page" data-page="${hd.page - 1}" ${hd.page <= 0 ? "disabled" : ""}>
            ${esc(t("btn_prev_page"))}
          </button>
          <span>${hd.page + 1} / ${hd.total_pages}</span>
          <button class="chip" data-action="hist-page" data-page="${hd.page + 1}" ${hd.page + 1 >= hd.total_pages ? "disabled" : ""}>
            ${esc(t("btn_next_page"))}
          </button>
        </div>
      `
          : ""
      }
    </div>
  `;
}

/* =========================================================================
 * SCREEN 4: OUTSTANDING DEBTS (WHO OWES ME)
 * ========================================================================= */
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

    <div class="card">
      <div class="card-header">
        <h2 class="card-title">${esc(t("wa_kpi_total_owed"))} (${items.length})</h2>
        <strong class="text-debt">${esc(totalOwed)} ${cur}</strong>
      </div>
      ${
        items.length === 0
          ? `<div class="empty-state text-preline">${esc(t("who_owes_empty"))}</div>`
          : `
          <div class="row-list">
            ${items
              .map(
                (c) => `
              <div class="list-row clickable" data-action="open-ledger" data-cid="${c.id}">
                ${renderAvatar(c.display_name, c.is_linked)}
                <div class="row-main">
                  <div class="row-title">${esc(c.display_name)}</div>
                  <div class="row-subtitle">
                    <span class="${c.days_overdue >= 7 ? "text-warn" : ""}">${esc(formatAge(c.days_overdue))}</span>
                  </div>
                </div>
                <div class="row-end">
                  <div class="row-amount text-debt">${esc(c.balance_etb)} ${cur}</div>
                  <div class="row-inline">
                    <button class="icon-btn" data-action="remind-cust" data-cid="${c.id}" aria-label="${esc(t("btn_cust_remind"))}">${svgIcon("bell", "icon-sm")}</button>
                    <button class="btn btn-sm btn-paid" data-action="open-entry" data-type="payment" data-cid="${c.id}">${svgIcon("check", "icon-sm")} ${esc(t("btn_cust_payment"))}</button>
                  </div>
                </div>
              </div>
            `
              )
              .join("")}
          </div>
        `
      }
    </div>
  `;
}

/* =========================================================================
 * SCREEN 2: CUSTOMER LIST DIRECTORY
 * ========================================================================= */
function renderOwnerCustomersTab() {
  const custs = filteredCustomers();
  return `
    <div class="row-inline" style="margin-bottom:12px">
      <div class="search-wrap">
        ${svgIcon("search", "icon-sm")}
        <input
          class="search-box"
          id="cust-search-input"
          type="search"
          placeholder="${esc(t("wa_search_placeholder"))}"
          value="${esc(state.searchQuery)}"
        />
      </div>
      <button class="btn btn-primary" data-action="open-add-customer" aria-label="${esc(t("btn_add_customer"))}">
        ${svgIcon("userPlus", "icon-sm")}
      </button>
    </div>

    <div class="card">
      <div class="card-header">
        <h2 class="card-title">${svgIcon("users", "icon-sm")} ${esc(t("wa_tab_customers"))} (${custs.length})</h2>
      </div>
      ${
        custs.length === 0
          ? `<div class="empty-state">${esc(
              state.customers.length === 0
                ? t("customers_empty")
                : t("customers_search_none", { query: state.searchQuery })
            )}</div>`
          : `
          <div class="row-list">
            ${custs
              .map(
                (c) => `
              <div class="list-row clickable" data-action="open-ledger" data-cid="${c.id}">
                ${renderAvatar(c.display_name, c.is_linked)}
                <div class="row-main">
                  <div class="row-title">${esc(c.display_name)}</div>
                  <div class="row-subtitle">
                    ${c.phone ? `<span>${esc(c.phone)}</span>` : ""}
                    ${renderBalanceBadge(c.balance_type, c.balance_etb)}
                  </div>
                </div>
                <div class="row-actions">
                  <button class="icon-btn icon-btn-debt" data-action="open-entry" data-type="credit" data-cid="${c.id}" aria-label="${esc(t("btn_cust_credit"))}">${svgIcon("plus", "icon-sm")}</button>
                  <button class="icon-btn icon-btn-paid" data-action="open-entry" data-type="payment" data-cid="${c.id}" aria-label="${esc(t("btn_cust_payment"))}">${svgIcon("check", "icon-sm")}</button>
                </div>
              </div>
            `
              )
              .join("")}
          </div>
        `
      }
    </div>
  `;
}

function formatSantimEtb(santim) {
  const abs = Math.abs(Math.trunc(Number(santim) || 0));
  const birr = Math.floor(abs / 100);
  const cents = abs % 100;
  const birrStr = birr.toLocaleString("en-US");
  return cents === 0 ? birrStr : `${birrStr}.${String(cents).padStart(2, "0")}`;
}

function renderOwnerSettingsTab() {
  const shop = state.shop;
  if (state.shopRole !== "owner") {
    return `
      <div class="settings-group">
        <div class="settings-row">
          <div class="settings-row-main">
            <div class="settings-row-title">${esc(shop.name)}</div>
            <div class="settings-row-sub">${esc(t("badge_helper_role"))}</div>
          </div>
          <span class="badge neutral">${esc(t("badge_helper_role"))}</span>
        </div>
        <button class="settings-row clickable" data-action="toggle-lang">
          <span class="row-inline">${svgIcon("globe", "icon-sm")} <span class="settings-row-title">${esc(t("btn_switch_lang"))}</span></span>
          ${svgIcon("chevronRight", "icon-sm")}
        </button>
      </div>
      <button class="btn btn-danger btn-block" data-action="helper-leave">${svgIcon("logOut", "icon-sm")} ${esc(t("btn_helper_leave"))}</button>
    `;
  }

  const sumStatus = shop.daily_summary_enabled
    ? t("summary_status_on")
    : t("summary_status_off");
  const helpersRows =
    state.helpers.length === 0
      ? `<div class="settings-row"><div class="settings-row-sub">${esc(t("helpers_empty"))}</div></div>`
      : state.helpers
          .map(
            (h) => `
          <div class="settings-row">
            ${renderAvatar(h.display_name, false, true)}
            <div class="settings-row-main">
              <div class="settings-row-title">${esc(h.display_name)}</div>
              <div class="settings-row-sub">${esc(h.added_date || "")}</div>
            </div>
            <button class="icon-btn icon-btn-danger" data-action="remove-helper" data-hid="${h.id}" aria-label="${esc(t("btn_remove_helper", { name: h.display_name }))}">${svgIcon("x", "icon-sm")}</button>
          </div>
        `
          )
          .join("");

  return `
    <div class="settings-group">
      <div class="settings-row">
        <span class="tx-icon tx-icon-paid">${svgIcon("store", "icon-sm")}</span>
        <div class="settings-row-main">
          <div class="settings-row-title">${esc(shop.name)}</div>
          <div class="settings-row-sub">${esc(sumStatus)}</div>
        </div>
        <button class="btn btn-sm btn-secondary" data-action="open-rename-shop">${svgIcon("edit", "icon-sm")} ${esc(t("btn_rename_shop"))}</button>
      </div>
    </div>

    <div class="settings-group">
      <div class="card-header">
        <h2 class="card-title">${svgIcon("users", "icon-sm")} ${esc(t("btn_manage_helpers"))} (${state.helpers.length})</h2>
      </div>
      ${helpersRows}
      <button class="settings-row clickable" data-action="invite-helper">
        <span class="row-inline text-paid">${svgIcon("userPlus", "icon-sm")} <span class="settings-row-title">${esc(t("btn_invite_helper"))}</span></span>
        ${svgIcon("chevronRight", "icon-sm")}
      </button>
    </div>

    <div class="settings-group">
      <button class="settings-row clickable" data-action="export-csv" ${state.busy ? "disabled" : ""}>
        <span class="row-inline">${svgIcon("download", "icon-sm")} <span class="settings-row-title">${esc(t("btn_export_csv"))}</span></span>
        ${svgIcon("chevronRight", "icon-sm")}
      </button>
      <button class="settings-row clickable" data-action="toggle-summary">
        <span class="row-inline">${svgIcon("bell", "icon-sm")}
          <span class="settings-row-main">
            <div class="settings-row-title">${esc(shop.daily_summary_enabled ? t("btn_toggle_summary_off") : t("btn_toggle_summary_on"))}</div>
            <div class="settings-row-sub">${esc(sumStatus)}</div>
          </span>
        </span>
        <span class="badge ${shop.daily_summary_enabled ? "paid" : "neutral"}">${shop.daily_summary_enabled ? "ON" : "OFF"}</span>
      </button>
      <button class="settings-row clickable" data-action="toggle-lang">
        <span class="row-inline">${svgIcon("globe", "icon-sm")} <span class="settings-row-title">${esc(t("btn_switch_lang"))}</span></span>
        ${svgIcon("chevronRight", "icon-sm")}
      </button>
    </div>
  `;
}

/* =========================================================================
 * SCREEN 10 & 8: CUSTOMER MY TABS (PERSONAL FINANCIAL STATEMENT & VERIFICATION)
 * ========================================================================= */
function renderCustomerTabStatementPage() {
  const td = state.customerTabDetail.tabData;
  const activeFilter = state.customerTabDetail.filter || "all";
  const c = td.customer;
  const cur = esc(t("currency_etb"));
  const allItems = td.items || [];
  const items =
    activeFilter === "all"
      ? allItems
      : allItems.filter((it) => it.entry_type === activeFilter);

  return `
    <div class="topbar">
      <div class="topbar-left">
        <button class="icon-btn" data-action="close-my-tab" aria-label="${esc(t("btn_cancel"))}">${svgIcon("chevronLeft")}</button>
        <div class="topbar-title-wrap">
          <h1 class="topbar-title">${esc(td.shop_name)}</h1>
          <div class="topbar-sub">${esc(c.display_name)}</div>
        </div>
      </div>
    </div>

    <div class="container">
      <div class="stat-strip">
        <div class="kpi-card">
          <div class="kpi-label">${esc(t("wa_cust_total_taken"))}</div>
          <div class="kpi-val owed">${esc(td.total_credit_etb)}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">${esc(t("wa_cust_total_paid"))}</div>
          <div class="kpi-val paid">${esc(td.total_paid_etb)}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">${esc(t("wa_cust_current_bal"))}</div>
          <div class="kpi-val ${c.balance_type === "owed" ? "owed" : c.balance_type === "credit" ? "surplus" : "paid"}">${esc(c.balance_etb)} ${cur}</div>
        </div>
      </div>

      <div class="filter-pills">
        <button class="chip ${activeFilter === "all" ? "active" : ""}" data-action="my-tab-filter" data-filter="all">${esc(t("wa_filter_all"))} (${allItems.length})</button>
        <button class="chip ${activeFilter === "credit" ? "active" : ""}" data-action="my-tab-filter" data-filter="credit">${esc(t("wa_filter_items_taken"))}</button>
        <button class="chip ${activeFilter === "payment" ? "active" : ""}" data-action="my-tab-filter" data-filter="payment">${esc(t("wa_filter_payments_made"))}</button>
      </div>

      <div class="card">
        <div class="card-header">
          <h2 class="card-title">${svgIcon("receipt", "icon-sm")} ${esc(t("wa_cust_records_title", { count: items.length }))}</h2>
        </div>
        ${
          items.length === 0
            ? `<div class="empty-state">${esc(t("customer_ledger_empty"))}</div>`
            : `
            <div class="row-list">
              ${items
                .map((it) => {
                  const isCr = it.entry_type === "credit";
                  const isOb = Boolean(it.is_opening_balance);
                  const desc = it.note
                    ? esc(it.note)
                    : esc(
                        isOb
                          ? t("note_opening_balance")
                          : isCr
                          ? t("wa_default_credit_item")
                          : t("wa_default_payment_item")
                      );
                  const verifyRow =
                    it.confirmation_status === "pending"
                      ? `
                      <div class="quick-actions-grid" style="margin:8px 0 0;width:100%">
                        <button class="btn btn-sm btn-paid" data-action="respond-entry" data-eid="${it.entry_id}" data-decision="confirmed" data-cid="${c.id}">
                          ${svgIcon("check", "icon-sm")} ${esc(t("btn_entry_correct"))}
                        </button>
                        <button class="btn btn-sm btn-danger" data-action="respond-entry" data-eid="${it.entry_id}" data-decision="disputed" data-cid="${c.id}">
                          ${svgIcon("x", "icon-sm")} ${esc(t("btn_entry_wrong"))}
                        </button>
                      </div>
                    `
                      : "";
                  return `
                    <div class="tx-row" style="flex-direction:column;align-items:stretch">
                      <div class="row-between">
                        <div class="row-inline" style="min-width:0;flex:1">
                          ${renderTxIcon(it.entry_type, isOb)}
                          <div class="row-main">
                            <div class="row-title">${desc}</div>
                            <div class="row-subtitle">
                              <span>${esc(it.date_label)} · ${esc(it.time_label || "")}</span>
                              ${isOb ? `<span class="badge opening">${esc(t("note_opening_balance"))}</span>` : ""}
                            </div>
                          </div>
                        </div>
                        <div class="row-end">
                          <div class="row-amount ${isCr ? "text-debt" : "text-paid"}">${isCr ? "+" : "−"}${esc(it.amount_etb)} ${cur}</div>
                          ${it.confirmation_status !== "pending" ? renderStatusBadge(it.confirmation_status) : ""}
                        </div>
                      </div>
                      ${verifyRow}
                    </div>
                  `;
                })
                .join("")}
            </div>
          `
        }
      </div>

      <button class="btn btn-danger btn-block" data-action="ask-self-unlink" data-cid="${c.id}" data-shop="${esc(td.shop_name)}">
        ${svgIcon("logOut", "icon-sm")} ${esc(t("btn_unlink_self"))}
      </button>
    </div>
  `;
}

function renderCustomerMyTabsMode() {
  if (state.customerTabDetail) {
    return renderCustomerTabStatementPage();
  }
  const cur = esc(t("currency_etb"));
  const totalOwedSantim = state.linkedTabs.reduce(
    (acc, tab) => acc + (tab.balance_santim > 0 ? tab.balance_santim : 0),
    0
  );
  const switchBtn = state.shop
    ? `<button class="chip" data-action="switch-mode" data-mode="owner">${svgIcon("store", "icon-sm")} ${esc(t("wa_switch_to_my_shop"))}</button>`
    : `<button class="chip" data-action="switch-mode" data-mode="onboarding">${svgIcon("store", "icon-sm")} ${esc(t("wa_open_new_shop"))}</button>`;

  return `
    <div class="topbar">
      <h1 class="topbar-title row-inline">${svgIcon("receipt", "icon-sm")} <span>${esc(t("wa_switch_to_my_tabs"))}</span></h1>
      <div class="topbar-actions">
        ${switchBtn}
        <button class="icon-btn" data-action="toggle-lang" aria-label="${esc(t("btn_switch_lang"))}">${svgIcon("globe", "icon-sm")}</button>
      </div>
    </div>
    <div class="container">
      ${
        state.linkedTabs.length > 0
          ? `
        <div class="balance-card">
          <div class="balance-card-label">${esc(t("wa_my_tabs_total_owed"))}</div>
          <div class="balance-card-amount">${esc(formatSantimEtb(totalOwedSantim))} ${cur}</div>
          <div class="balance-card-sub">${esc(t("wa_my_tabs_shops_count", { count: state.linkedTabs.length }))}</div>
        </div>
      `
          : ""
      }
      ${
        state.linkedTabs.length === 0
          ? `<div class="empty-state text-preline">${esc(t("my_tabs_empty"))}</div>`
          : `
          <div class="card">
            <div class="row-list">
              ${state.linkedTabs
                .map(
                  (tab) => `
                <div class="list-row clickable" data-action="open-my-tab" data-cid="${tab.customer_id}">
                  <span class="tx-icon tx-icon-paid">${svgIcon("store", "icon-sm")}</span>
                  <div class="row-main">
                    <div class="row-title">${esc(tab.shop_name)}</div>
                    <div class="row-subtitle">${esc(tab.customer_name)}</div>
                  </div>
                  <div class="row-end">
                    ${renderBalanceBadge(tab.balance_type, tab.balance_etb)}
                  </div>
                  ${svgIcon("chevronRight", "icon-sm")}
                </div>
              `
                )
                .join("")}
            </div>
          </div>
        `
      }
    </div>
  `;
}

/* =========================================================================
 * ACTION MODALS / SHEETS
 * ========================================================================= */
function renderSheet() {
  const s = state.sheet;
  if (!s) return "";
  const cur = esc(t("currency_etb"));

  if (s.kind === "quick_picker") {
    const q = (s.query || "").trim().toLowerCase();
    const isCredit = s.entryType === "credit";
    const list = state.customers.filter(
      (c) =>
        (!q || c.display_name.toLowerCase().includes(q) || (c.phone && c.phone.includes(q))) &&
        (isCredit || c.balance_santim > 0 || q.length > 0)
    );
    const displayList = list.length > 0 || isCredit || q ? list : state.customers;
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-handle"></div>
          <div class="sheet-header">
            <h2 class="sheet-title">${esc(isCredit ? t("btn_record_credit") : t("btn_record_payment"))}</h2>
            <button class="icon-btn" data-action="close-sheet" aria-label="${esc(t("btn_cancel"))}">${svgIcon("x", "icon-sm")}</button>
          </div>
          <div class="search-wrap" style="margin-bottom:12px">
            ${svgIcon("search", "icon-sm")}
            <input class="search-box" id="quick-picker-search" type="search" placeholder="${esc(t("wa_search_placeholder"))}" value="${esc(s.query || "")}" />
          </div>
          ${
            displayList.length === 0
              ? `<div class="empty-state">${esc(t("customers_empty"))}</div>`
              : `<div class="row-list">
                  ${displayList
                    .slice(0, 25)
                    .map(
                      (c) => `
                    <div class="list-row clickable" data-action="open-entry" data-type="${esc(s.entryType)}" data-cid="${c.id}">
                      ${renderAvatar(c.display_name, c.is_linked, true)}
                      <div class="row-main">
                        <div class="row-title">${esc(c.display_name)}</div>
                        <div class="row-subtitle">${renderBalanceBadge(c.balance_type, c.balance_etb)}</div>
                      </div>
                      ${svgIcon("chevronRight", "icon-sm")}
                    </div>
                  `
                    )
                    .join("")}
                </div>`
          }
          <div class="sheet-actions">
            <button class="btn btn-secondary btn-block" data-action="open-add-customer">${svgIcon("userPlus", "icon-sm")} ${esc(t("btn_add_customer"))}</button>
          </div>
        </div>
      </div>
    `;
  }

  if (s.kind === "entry") {
    const c = s.customer;
    const isCredit = s.entryType === "credit";
    const isOb = Boolean(s.isOpeningBalance) && isCredit;
    const title = isCredit ? t("btn_cust_credit") : t("btn_cust_payment");
    const calc = evaluateEtbSum(s.amountRaw || "");
    const calcPreview =
      calc.ok && calc.isMultiTerm
        ? `<div class="calc-preview">${esc(
            t("wa_calc_total", { total: calc.formattedEtb, currency: t("currency_etb") })
          )}</div>`
        : "";
    const fullPayBtn =
      !isCredit && c.balance_santim > 0
        ? `<button type="button" class="btn btn-paid btn-block" style="margin-bottom:12px" data-action="fill-full-pay" data-amount="${esc(
            c.balance_etb.replace(/,/g, "")
          )}">${svgIcon("check", "icon-sm")} ${esc(t("btn_pay_full", { amount: c.balance_etb, currency: t("currency_etb") }))}</button>`
        : "";
    const todayIso = new Date().toISOString().slice(0, 10);
    const obSection = isCredit
      ? `<div class="field-group" style="margin-bottom:12px">
           <div>
             <button type="button" class="chip ${isOb ? "active" : ""}" data-action="fill-opening-balance">
               ${svgIcon("bookOpen", "icon-sm")} ${esc(t("btn_opening_balance_chip"))}
             </button>
           </div>
           ${
             isOb
               ? `<div class="field-hint">${esc(t("wa_opening_hint"))}</div>
                  <label class="field-label" for="entry-date-input">${esc(t("wa_opening_date_label"))}</label>
                  <input class="field-input" id="entry-date-input" type="date" max="${todayIso}" value="${esc(s.entryDate || "")}" />`
               : ""
           }
         </div>`
      : "";

    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-handle"></div>
          <div class="sheet-header">
            <div class="row-inline">
              ${renderAvatar(c.display_name, c.is_linked, true)}
              <div>
                <h2 class="sheet-title">${esc(title)}</h2>
                <div class="topbar-sub">${esc(c.display_name)}</div>
              </div>
            </div>
            <button class="icon-btn" data-action="close-sheet" aria-label="${esc(t("btn_cancel"))}">${svgIcon("x", "icon-sm")}</button>
          </div>
          <div style="margin-bottom:12px">${renderBalanceBadge(c.balance_type, c.balance_etb)}</div>
          ${fullPayBtn}
          <form id="entry-form">
            <div class="calc-row">
              <span>${esc(t("wa_calc_hint"))}</span>
              <button type="button" class="chip" data-action="append-plus">${svgIcon("plus", "icon-sm")} +</button>
            </div>
            <input class="field-input field-input-amount" id="entry-amount-input" type="text" inputmode="decimal" placeholder="150" value="${esc(s.amountRaw || "")}" required />
            ${calcPreview}
            ${obSection}
            <input class="field-input" id="entry-note-input" type="text" maxlength="120" placeholder="${esc(t("wa_note_placeholder"))}" value="${esc(s.noteRaw || "")}" />
            ${s.errorMsg ? `<div class="field-error">${esc(s.errorMsg)}</div>` : ""}
            <button class="btn btn-lg btn-primary btn-block" type="submit" ${state.busy ? "disabled" : ""}>
              ${svgIcon("check", "icon-sm")} ${esc(t("wa_btn_save"))}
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
          <div class="sheet-handle"></div>
          <div class="sheet-header">
            <h2 class="sheet-title row-inline text-warn">${svgIcon("alertTriangle")} ${esc(s.customer.display_name)}</h2>
            <button class="icon-btn" data-action="close-sheet" aria-label="${esc(t("btn_cancel"))}">${svgIcon("x", "icon-sm")}</button>
          </div>
          <div class="confirm-summary">
            <div class="confirm-row"><span class="text-muted">${esc(t("label_owed"))}</span><strong>${esc(s.owedEtb)} ${cur}</strong></div>
            <div class="confirm-row"><span class="text-muted">${esc(t("label_paid"))}</span><strong class="text-paid">${esc(s.paidEtb)} ${cur}</strong></div>
            <div class="confirm-row"><span class="text-muted">${esc(t("label_credit_surplus"))}</span><strong class="text-surplus">${esc(s.surplusEtb)} ${cur}</strong></div>
          </div>
          <div class="sheet-actions">
            <button class="btn btn-lg btn-primary btn-block" data-action="confirm-overpay-submit" ${state.busy ? "disabled" : ""}>
              ${svgIcon("check", "icon-sm")} ${esc(t("btn_confirm_overpay_yes"))}
            </button>
            <button class="btn btn-secondary btn-block" data-action="close-sheet">${esc(t("btn_cancel"))}</button>
          </div>
        </div>
      </div>
    `;
  }

  if (s.kind === "receipt") {
    const c = s.customer;
    const isCr = s.entry.entry_type === "credit";
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-handle"></div>
          <div class="sheet-header">
            <h2 class="sheet-title row-inline text-paid">${svgIcon("check")} ${esc(t("wa_receipt_saved_title"))}</h2>
            <button class="icon-btn" data-action="close-sheet" aria-label="${esc(t("wa_btn_done"))}">${svgIcon("x", "icon-sm")}</button>
          </div>
          <div class="confirm-summary">
            <div class="confirm-row"><span class="text-muted">${esc(t("wa_col_customer"))}</span><strong>${esc(c.display_name)}</strong></div>
            <div class="confirm-row"><span class="text-muted">${esc(t("wa_col_amount"))}</span><strong class="${isCr ? "text-debt" : "text-paid"}">${isCr ? "+" : "−"}${esc(s.entry.amount_etb)} ${cur}</strong></div>
            <div class="confirm-row"><span class="text-muted">${esc(t("wa_cust_current_bal"))}</span>${renderBalanceBadge(c.balance_type, c.balance_etb)}</div>
          </div>
          ${s.shareText ? `<div class="copy-box">${esc(s.shareText)}</div>` : ""}
          <div class="sheet-actions">
            ${
              s.shareText
                ? `<button class="btn btn-secondary btn-block" data-action="copy-text" data-text="${esc(s.shareText)}">${svgIcon("copy", "icon-sm")} ${esc(t("wa_btn_copy"))}</button>`
                : ""
            }
            <button class="btn btn-primary btn-block" data-action="close-sheet">${esc(t("wa_btn_done"))}</button>
          </div>
        </div>
      </div>
    `;
  }

  if (s.kind === "confirm_undo" || s.kind === "confirm_void_dispute") {
    const isUndo = s.kind === "confirm_undo";
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-handle"></div>
          <div class="sheet-header">
            <h2 class="sheet-title row-inline text-debt">${svgIcon(isUndo ? "undo" : "trash")} ${esc(t(isUndo ? "wa_confirm_undo_title" : "wa_confirm_void_title"))}</h2>
            <button class="icon-btn" data-action="close-sheet" aria-label="${esc(t("btn_cancel"))}">${svgIcon("x", "icon-sm")}</button>
          </div>
          <p class="text-preline">${esc(
            t(isUndo ? "wa_confirm_undo_desc" : "wa_confirm_void_desc", {
              amount: s.amountEtb,
              currency: t("currency_etb"),
            })
          )}</p>
          <div class="sheet-actions">
            <button class="btn btn-danger btn-block" data-action="${isUndo ? "confirm-undo-yes" : "confirm-void-yes"}" data-eid="${s.entryId}" data-cid="${s.customerId}" ${state.busy ? "disabled" : ""}>
              ${esc(t(isUndo ? "btn_undo_entry" : "btn_void_disputed_entry"))}
            </button>
            <button class="btn btn-secondary btn-block" data-action="close-sheet">${esc(t("btn_cancel"))}</button>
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
          <div class="sheet-handle"></div>
          <div class="sheet-header">
            <h2 class="sheet-title">${esc(isEdit ? t("btn_cust_edit") : t("btn_add_customer"))}</h2>
            <button class="icon-btn" data-action="close-sheet" aria-label="${esc(t("btn_cancel"))}">${svgIcon("x", "icon-sm")}</button>
          </div>
          <form id="customer-form">
            <input class="field-input" id="cust-name-field" type="text" maxlength="60" placeholder="${esc(t("ask_customer_name").split("\n")[0])}" value="${esc(s.displayName || "")}" required />
            <input class="field-input" id="cust-phone-field" type="tel" placeholder="${esc(t("wa_phone_placeholder"))}" value="${esc(s.phone || "")}" />
            ${s.errorMsg ? `<div class="field-error">${esc(s.errorMsg)}</div>` : ""}
            ${
              s.dupCustomer
                ? `
              <div class="sheet-actions">
                <button type="button" class="btn btn-secondary btn-block" data-action="open-ledger" data-cid="${s.dupCustomer.id}">${esc(t("btn_dup_open_existing"))}</button>
                <button type="button" class="btn btn-primary btn-block" data-action="force-dup-customer">${esc(t("btn_dup_save_anyway"))}</button>
              </div>
            `
                : `<button class="btn btn-lg btn-primary btn-block" type="submit" ${state.busy ? "disabled" : ""}>${esc(t("wa_btn_save"))}</button>`
            }
          </form>
        </div>
      </div>
    `;
  }

  if (s.kind === "qr") {
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet" style="text-align:center">
          <div class="sheet-handle"></div>
          <div class="sheet-header">
            <h2 class="sheet-title">${esc(s.title || t("btn_cust_link_qr"))}</h2>
            <button class="icon-btn" data-action="close-sheet" aria-label="${esc(t("btn_cancel"))}">${svgIcon("x", "icon-sm")}</button>
          </div>
          <img class="qr-img" src="${esc(s.qrDataUrl)}" alt="QR Code" />
          <div class="copy-box">${esc(s.forwardText)}</div>
          <button class="btn btn-primary btn-block" data-action="copy-text" data-text="${esc(s.forwardText)}">${svgIcon("copy", "icon-sm")} ${esc(t("wa_btn_copy"))}</button>
        </div>
      </div>
    `;
  }

  if (s.kind === "confirm_helper_leave") {
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-handle"></div>
          <div class="sheet-header">
            <h2 class="sheet-title row-inline text-warn">${svgIcon("alertTriangle")} ${esc(t("btn_helper_leave"))}</h2>
            <button class="icon-btn" data-action="close-sheet" aria-label="${esc(t("btn_cancel"))}">${svgIcon("x", "icon-sm")}</button>
          </div>
          <p class="text-preline">${esc(t("helper_leave_confirm_prompt", { shop_name: state.shop ? state.shop.name : "" }))}</p>
          <div class="sheet-actions">
            <button class="btn btn-danger btn-block" data-action="helper-leave-yes">${esc(t("btn_helper_leave_yes"))}</button>
            <button class="btn btn-secondary btn-block" data-action="close-sheet">${esc(t("btn_cancel"))}</button>
          </div>
        </div>
      </div>
    `;
  }

  if (s.kind === "confirm_self_unlink") {
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-handle"></div>
          <div class="sheet-header">
            <h2 class="sheet-title row-inline text-warn">${svgIcon("alertTriangle")} ${esc(s.shopName)}</h2>
            <button class="icon-btn" data-action="close-sheet" aria-label="${esc(t("btn_cancel"))}">${svgIcon("x", "icon-sm")}</button>
          </div>
          <p class="text-preline">${esc(t("confirm_unlink_self", { shop_name: s.shopName }))}</p>
          <div class="sheet-actions">
            <button class="btn btn-danger btn-block" data-action="self-unlink" data-cid="${s.customerId}">${esc(t("btn_confirm_unlink_yes"))}</button>
            <button class="btn btn-secondary btn-block" data-action="close-sheet">${esc(t("btn_cancel"))}</button>
          </div>
        </div>
      </div>
    `;
  }

  if (s.kind === "copy_modal") {
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-handle"></div>
          <div class="sheet-header">
            <h2 class="sheet-title">${esc(s.title || t("btn_cust_remind"))}</h2>
            <button class="icon-btn" data-action="close-sheet" aria-label="${esc(t("btn_cancel"))}">${svgIcon("x", "icon-sm")}</button>
          </div>
          <div class="copy-box">${esc(s.copyText)}</div>
          <button class="btn btn-primary btn-block" data-action="copy-text" data-text="${esc(s.copyText)}">${svgIcon("copy", "icon-sm")} ${esc(t("wa_btn_copy"))}</button>
        </div>
      </div>
    `;
  }

  if (s.kind === "confirm_delete") {
    const c = s.customer;
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-handle"></div>
          <div class="sheet-header">
            <h2 class="sheet-title row-inline text-debt">${svgIcon("trash")} ${esc(c.display_name)}</h2>
            <button class="icon-btn" data-action="close-sheet" aria-label="${esc(t("btn_cancel"))}">${svgIcon("x", "icon-sm")}</button>
          </div>
          <p class="text-preline">${esc(
            t("confirm_delete_customer", {
              name: c.display_name,
              balance_label: c.balance_type === "credit" ? t("label_credit_surplus") : t("label_owed"),
              balance_amount: c.balance_etb,
              currency: t("currency_etb"),
            })
          )}</p>
          <div class="sheet-actions">
            <button class="btn btn-danger btn-block" data-action="confirm-delete-yes" data-cid="${c.id}">${esc(t("btn_confirm_delete_yes"))}</button>
            <button class="btn btn-secondary btn-block" data-action="close-sheet">${esc(t("btn_cancel"))}</button>
          </div>
        </div>
      </div>
    `;
  }

  if (s.kind === "rename_shop") {
    return `
      <div class="sheet-backdrop" data-action="backdrop-close">
        <div class="sheet">
          <div class="sheet-handle"></div>
          <div class="sheet-header">
            <h2 class="sheet-title">${esc(t("btn_rename_shop"))}</h2>
            <button class="icon-btn" data-action="close-sheet" aria-label="${esc(t("btn_cancel"))}">${svgIcon("x", "icon-sm")}</button>
          </div>
          <form id="rename-shop-form">
            <input class="field-input" id="rename-shop-input" type="text" maxlength="60" value="${esc(state.shop.name)}" required />
            <button class="btn btn-lg btn-primary btn-block" type="submit">${esc(t("wa_btn_save"))}</button>
          </form>
        </div>
      </div>
    `;
  }

  return "";
}

function renderApp() {
  renderOfflineBanner();
  syncTelegramBackButton();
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

  // Dedicated Full-Page Customer Detail & Itemized History
  if (state.customerDetail) {
    app.innerHTML = renderCustomerDetailPage() + renderSheet();
    return;
  }

  const tabsSwitchBtn =
    state.linkedTabs.length > 0
      ? `<button class="pill-btn" data-action="switch-mode" data-mode="customer">${esc(t("wa_switch_to_my_tabs"))}</button>`
      : "";

  let tabBody = "";
  if (state.activeTab === "home") tabBody = renderOwnerDashboardTab();
  else if (state.activeTab === "history") tabBody = renderOwnerHistoryTab();
  else if (state.activeTab === "owes") tabBody = renderOwnerOwesTab();
  else if (state.activeTab === "customers") tabBody = renderOwnerCustomersTab();
  else tabBody = renderOwnerSettingsTab();

  const helperBadge =
    state.shopRole === "helper"
      ? ` <span class="badge neutral">${esc(t("badge_helper_role"))}</span>`
      : "";

  app.innerHTML = `
    <div class="topbar">
      <div class="topbar-title-wrap">
        <h1 class="topbar-title row-inline">${svgIcon("store", "icon-sm")} <span>${esc(state.shop.name)}</span>${helperBadge}</h1>
        <div class="topbar-sub">${esc(state.summary ? state.summary.date_label : "")}</div>
      </div>
      ${tabsSwitchBtn}
    </div>
    <div class="container">${tabBody}</div>
    <nav class="bottom-nav" aria-label="Main navigation">
      <button class="${state.activeTab === "home" ? "active" : ""}" data-action="nav-tab" data-tab="home">
        <span class="nav-icon">${svgIcon("home")}</span><span>${esc(t("wa_tab_home"))}</span>
      </button>
      <button class="${state.activeTab === "history" ? "active" : ""}" data-action="nav-tab" data-tab="history">
        <span class="nav-icon">${svgIcon("clock")}</span><span>${esc(t("wa_tab_history"))}</span>
      </button>
      <button class="${state.activeTab === "owes" ? "active" : ""}" data-action="nav-tab" data-tab="owes">
        <span class="nav-icon">${svgIcon("wallet")}</span><span>${esc(t("wa_tab_owes"))}</span>
      </button>
      <button class="${state.activeTab === "customers" ? "active" : ""}" data-action="nav-tab" data-tab="customers">
        <span class="nav-icon">${svgIcon("users")}</span><span>${esc(t("wa_tab_customers"))}</span>
      </button>
      <button class="${state.activeTab === "settings" ? "active" : ""}" data-action="nav-tab" data-tab="settings">
        <span class="nav-icon">${svgIcon("settings")}</span><span>${esc(t("wa_tab_settings"))}</span>
      </button>
    </nav>
    ${renderSheet()}
  `;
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
      is_opening_balance: Boolean(s.isOpeningBalance) && s.entryType === "credit",
      entry_date:
        s.isOpeningBalance && s.entryType === "credit" && s.entryDate
          ? s.entryDate
          : null,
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
  const savedEntry = res.data.entry;
  const shareText = !savedCustomer.is_linked ? res.data.share_text : "";
  state.sheet = null;
  await refreshBootstrap();
  await openCustomerDetailPage(savedCustomer.id);
  state.sheet = {
    kind: "receipt",
    customer: savedCustomer,
    entry: savedEntry,
    shareText,
  };
  renderApp();
}

let historySearchDebounce = null;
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
  } else if (target.id === "history-search-input") {
    const val = target.value;
    state.historyQuery = val;
    clearTimeout(historySearchDebounce);
    historySearchDebounce = setTimeout(async () => {
      await loadShopHistory({ filter: state.historyFilter, query: val, page: 0 });
      const nextInput = document.getElementById("history-search-input");
      if (nextInput) {
        nextInput.focus();
        nextInput.setSelectionRange(val.length, val.length);
      }
    }, 220);
  } else if (target.id === "quick-picker-search" && state.sheet) {
    state.sheet.query = target.value;
    const pos = target.selectionStart;
    renderApp();
    const nextInput = document.getElementById("quick-picker-search");
    if (nextInput) {
      nextInput.focus();
      nextInput.setSelectionRange(pos, pos);
    }
  } else if (target.id === "entry-amount-input" && state.sheet) {
    state.sheet.amountRaw = target.value;
    state.sheet.errorMsg = "";
  } else if (target.id === "entry-note-input" && state.sheet) {
    state.sheet.noteRaw = target.value;
  } else if (target.id === "entry-date-input" && state.sheet) {
    state.sheet.entryDate = target.value;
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
    await openCustomerDetailPage(cid);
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

  // Prevent row click when clicking an action button inside a table row
  if (action !== "open-ledger") {
    ev.stopPropagation();
  }

  if (action === "backdrop-close" && ev.target !== btn) return;
  if (action === "backdrop-close" || action === "close-sheet") {
    state.sheet = null;
    renderApp();
    return;
  }
  if (action === "close-customer-detail") {
    state.customerDetail = null;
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
    state.customerDetail = null;
    state.sheet = null;
    renderApp();
    return;
  }
  if (action === "nav-tab") {
    state.customerDetail = null;
    state.activeTab = btn.dataset.tab;
    if (state.activeTab === "owes") await loadWhoOwes(state.owesSort);
    else if (state.activeTab === "history") await loadShopHistory();
    else renderApp();
    return;
  }
  if (action === "jump-history") {
    state.customerDetail = null;
    state.activeTab = "history";
    await loadShopHistory({ filter: btn.dataset.filter || "all", query: "", page: 0 });
    return;
  }
  if (action === "jump-disputed") {
    state.customerDetail = null;
    state.activeTab = "history";
    await loadShopHistory({ filter: "disputed", query: "", page: 0 });
    return;
  }
  if (action === "jump-overdue") {
    state.customerDetail = null;
    state.activeTab = "owes";
    await loadWhoOwes("age");
    return;
  }
  if (action === "hist-filter") {
    await loadShopHistory({ filter: btn.dataset.filter, query: state.historyQuery, page: 0 });
    return;
  }
  if (action === "hist-page") {
    const nextP = Number(btn.dataset.page);
    if (nextP >= 0) {
      await loadShopHistory({
        filter: state.historyFilter,
        query: state.historyQuery,
        page: nextP,
      });
    }
    return;
  }
  if (action === "cust-filter" && state.customerDetail) {
    await openCustomerDetailPage(state.customerDetail.cid, btn.dataset.filter, 0);
    return;
  }
  if (action === "sort-owes") {
    await loadWhoOwes(btn.dataset.sort);
    return;
  }
  if (action === "open-quick-picker") {
    state.sheet = {
      kind: "quick_picker",
      entryType: btn.dataset.type || "credit",
      query: "",
    };
    renderApp();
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
      await openCustomerDetailPage(cid);
    }
    return;
  }
  if (action === "open-ledger") {
    state.sheet = null;
    await openCustomerDetailPage(Number(btn.dataset.cid));
    return;
  }
  if (action === "open-entry") {
    const cid = Number(btn.dataset.cid);
    const c =
      state.customers.find((x) => x.id === cid) ||
      (state.customerDetail && state.customerDetail.data.customer);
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
  if (action === "fill-opening-balance" && state.sheet) {
    const nextOb = !state.sheet.isOpeningBalance;
    state.sheet.isOpeningBalance = nextOb;
    const obText = t("note_opening_balance");
    if (nextOb && !state.sheet.noteRaw) state.sheet.noteRaw = obText;
    else if (!nextOb && state.sheet.noteRaw === obText) state.sheet.noteRaw = "";
    renderApp();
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
  if (action === "undo-entry" && state.customerDetail) {
    const eid = Number(btn.dataset.eid);
    const it = (state.customerDetail.data.items || []).find((x) => x.entry_id === eid);
    state.sheet = {
      kind: "confirm_undo",
      entryId: eid,
      customerId: Number(btn.dataset.cid),
      amountEtb: it ? it.amount_etb : "",
    };
    renderApp();
    return;
  }
  if (action === "confirm-undo-yes") {
    state.busy = true;
    renderApp();
    const res = await apiFetch(`/api/entries/${btn.dataset.eid}/undo`, { method: "POST" });
    state.busy = false;
    state.sheet = null;
    if (!res.ok) {
      showToast(res.data.message);
      renderApp();
      return;
    }
    await refreshBootstrap();
    await openCustomerDetailPage(Number(btn.dataset.cid), state.customerDetail ? state.customerDetail.filter : "all");
    return;
  }
  if (action === "void-dispute" && state.customerDetail) {
    const eid = Number(btn.dataset.eid);
    const it = (state.customerDetail.data.items || []).find((x) => x.entry_id === eid);
    state.sheet = {
      kind: "confirm_void_dispute",
      entryId: eid,
      customerId: Number(btn.dataset.cid),
      amountEtb: it ? it.amount_etb : "",
    };
    renderApp();
    return;
  }
  if (action === "confirm-void-yes") {
    state.busy = true;
    renderApp();
    const res = await apiFetch(`/api/entries/${btn.dataset.eid}/void-dispute`, {
      method: "POST",
    });
    state.busy = false;
    state.sheet = null;
    if (!res.ok) {
      showToast(res.data.message);
      renderApp();
      return;
    }
    await refreshBootstrap();
    await openCustomerDetailPage(Number(btn.dataset.cid), state.customerDetail ? state.customerDetail.filter : "all");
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
  if (action === "edit-cust" && state.customerDetail) {
    const c = state.customerDetail.data.customer;
    state.sheet = {
      kind: "edit_customer",
      customerId: c.id,
      displayName: c.display_name,
      phone: c.phone || "",
    };
    renderApp();
    return;
  }
  if (action === "ask-delete-cust" && state.customerDetail) {
    state.sheet = { kind: "confirm_delete", customer: state.customerDetail.data.customer };
    renderApp();
    return;
  }
  if (action === "confirm-delete-yes") {
    const res = await apiFetch(`/api/customers/${btn.dataset.cid}`, {
      method: "DELETE",
    });
    if (res.ok) {
      state.sheet = null;
      state.customerDetail = null;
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
    if (state.customerDetail) {
      await openCustomerDetailPage(state.customerDetail.cid, state.customerDetail.filter);
    }
    return;
  }
  if (action === "invite-helper") {
    const res = await apiFetch("/api/helpers/invite", { method: "POST" });
    if (!res.ok) {
      showToast(res.data.message || "Error");
      return;
    }
    state.sheet = {
      kind: "qr",
      title: t("btn_invite_helper"),
      qrDataUrl: res.data.qr_data_url,
      forwardText: res.data.forward_text,
    };
    renderApp();
    return;
  }
  if (action === "remove-helper") {
    const res = await apiFetch(`/api/helpers/${btn.dataset.hid}`, {
      method: "DELETE",
    });
    if (!res.ok) {
      showToast(res.data.message || "Error");
      return;
    }
    showToast(res.data.message);
    await refreshBootstrap();
    return;
  }
  if (action === "helper-leave") {
    state.sheet = { kind: "confirm_helper_leave" };
    renderApp();
    return;
  }
  if (action === "helper-leave-yes") {
    const res = await apiFetch("/api/helpers/leave", { method: "POST" });
    state.sheet = null;
    if (!res.ok) {
      showToast(res.data.message || "Error");
      renderApp();
      return;
    }
    showToast(res.data.message);
    await refreshBootstrap();
    return;
  }
  if (action === "export-csv") {
    state.busy = true;
    renderApp();
    const res = await apiFetch("/api/export-csv", { method: "POST" });
    state.busy = false;
    renderApp();
    if (!res.ok) {
      showToast(res.data.message || "Error");
      return;
    }
    showToast(res.data.message || t("cb_export_sent_toast"));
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
      state.customerTabDetail = { tabData: res.data, filter: "all" };
      renderApp();
    }
    return;
  }
  if (action === "close-my-tab") {
    state.customerTabDetail = null;
    renderApp();
    return;
  }
  if (action === "my-tab-filter" && state.customerTabDetail) {
    state.customerTabDetail.filter = btn.dataset.filter || "all";
    renderApp();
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
        state.customerTabDetail = {
          tabData: tabRes.data,
          filter: state.customerTabDetail ? state.customerTabDetail.filter : "all",
        };
        renderApp();
      }
    } else {
      showToast(res.data.message);
    }
    return;
  }
  if (action === "ask-self-unlink") {
    state.sheet = {
      kind: "confirm_self_unlink",
      customerId: Number(btn.dataset.cid),
      shopName: btn.dataset.shop || "",
    };
    renderApp();
    return;
  }
  if (action === "self-unlink") {
    const res = await apiFetch(`/api/my-tabs/${btn.dataset.cid}/unlink`, {
      method: "POST",
    });
    if (res.ok) {
      state.sheet = null;
      state.customerTabDetail = null;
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
