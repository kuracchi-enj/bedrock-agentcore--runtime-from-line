const config = window.LIFE_OS_CONFIG || {};

const TOKEN_STORAGE_KEY = "life-os-dashboard-tokens";
const PKCE_VERIFIER_KEY = "life-os-dashboard-pkce-verifier";
const PKCE_STATE_KEY = "life-os-dashboard-pkce-state";

const authStatus = document.querySelector("#auth-status");
const authButton = document.querySelector("#auth-button");
const messagePanel = document.querySelector("#message-panel");
const messageText = document.querySelector("#message-text");

const summaryPanel = document.querySelector("#summary-panel");
const tasksPanel = document.querySelector("#tasks-panel");
const financePanel = document.querySelector("#finance-panel");

const summaryCards = document.querySelector("#summary-cards");
const tasksList = document.querySelector("#tasks-list");
const financeList = document.querySelector("#finance-list");

const tasksFilterForm = document.querySelector("#tasks-filter-form");
const financeFilterForm = document.querySelector("#finance-filter-form");

function setMessage(text, { warning = false } = {}) {
  messageText.textContent = text;
  messageText.classList.toggle("warning", warning);
  messagePanel.classList.remove("hidden");
}

function hideMessage() {
  messagePanel.classList.add("hidden");
}

function showDashboardPanels() {
  summaryPanel.classList.remove("hidden");
  tasksPanel.classList.remove("hidden");
  financePanel.classList.remove("hidden");
}

function hideDashboardPanels() {
  summaryPanel.classList.add("hidden");
  tasksPanel.classList.add("hidden");
  financePanel.classList.add("hidden");
}

function loadTokens() {
  const raw = localStorage.getItem(TOKEN_STORAGE_KEY);
  if (!raw) {
    return null;
  }
  try {
    return JSON.parse(raw);
  } catch {
    localStorage.removeItem(TOKEN_STORAGE_KEY);
    return null;
  }
}

function saveTokens(tokens) {
  localStorage.setItem(TOKEN_STORAGE_KEY, JSON.stringify(tokens));
}

function clearTokens() {
  localStorage.removeItem(TOKEN_STORAGE_KEY);
}

function base64UrlEncode(bytes) {
  return btoa(String.fromCharCode(...bytes))
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/g, "");
}

function toIsoOrUndefined(datetimeLocalValue) {
  if (!datetimeLocalValue) {
    return undefined;
  }
  return new Date(datetimeLocalValue).toISOString();
}

function formatFinanceDateTime(value) {
  if (!value) {
    return "未設定";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  const weekdayMap = ["日", "月", "火", "水", "木", "金", "土"];
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  const weekday = weekdayMap[date.getDay()];
  const hours = String(date.getHours()).padStart(2, "0");
  const minutes = String(date.getMinutes()).padStart(2, "0");
  return `${year}/${month}/${day} (${weekday}) ${hours}:${minutes}`;
}

function formatTaskDateTime(value) {
  return formatFinanceDateTime(value);
}

async function sha256(input) {
  const bytes = new TextEncoder().encode(input);
  return crypto.subtle.digest("SHA-256", bytes);
}

function randomString(length = 64) {
  const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~";
  const randomValues = crypto.getRandomValues(new Uint8Array(length));
  return Array.from(randomValues, (value) => chars[value % chars.length]).join("");
}

async function beginLogin() {
  const verifier = randomString(96);
  const state = randomString(48);
  const challenge = base64UrlEncode(new Uint8Array(await sha256(verifier)));
  sessionStorage.setItem(PKCE_VERIFIER_KEY, verifier);
  sessionStorage.setItem(PKCE_STATE_KEY, state);

  const url = new URL(`${config.cognitoDomainBaseUrl}/oauth2/authorize`);
  url.searchParams.set("client_id", config.cognitoClientId);
  url.searchParams.set("response_type", "code");
  url.searchParams.set("scope", "openid email profile");
  url.searchParams.set("redirect_uri", config.redirectUri);
  url.searchParams.set("code_challenge_method", "S256");
  url.searchParams.set("code_challenge", challenge);
  url.searchParams.set("state", state);
  window.location.assign(url.toString());
}

async function maybeExchangeAuthorizationCode() {
  const url = new URL(window.location.href);
  const code = url.searchParams.get("code");
  const returnedState = url.searchParams.get("state");
  if (!code) {
    return;
  }

  const expectedState = sessionStorage.getItem(PKCE_STATE_KEY);
  const verifier = sessionStorage.getItem(PKCE_VERIFIER_KEY);
  if (!verifier || !expectedState || expectedState !== returnedState) {
    throw new Error("PKCE state validation failed");
  }

  const body = new URLSearchParams({
    grant_type: "authorization_code",
    client_id: config.cognitoClientId,
    code,
    redirect_uri: config.redirectUri,
    code_verifier: verifier,
  });
  const response = await fetch(`${config.cognitoDomainBaseUrl}/oauth2/token`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: body.toString(),
  });
  const payload = await response.json();
  if (!response.ok) {
    throw new Error(payload.error_description || "ログインに失敗しました。");
  }
  saveTokens(payload);
  sessionStorage.removeItem(PKCE_STATE_KEY);
  sessionStorage.removeItem(PKCE_VERIFIER_KEY);
  window.history.replaceState({}, document.title, config.redirectUri);
}

function logout() {
  clearTokens();
  const logoutUrl = new URL(`${config.cognitoDomainBaseUrl}/logout`);
  logoutUrl.searchParams.set("client_id", config.cognitoClientId);
  logoutUrl.searchParams.set("logout_uri", config.redirectUri);
  window.location.assign(logoutUrl.toString());
}

async function apiRequest(path, query = {}) {
  const tokens = loadTokens();
  if (!tokens?.id_token) {
    throw new Error("未ログインです。");
  }
  const url = new URL(`${config.dashboardApiBaseUrl}${path}`);
  Object.entries(query).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== "") {
      url.searchParams.set(key, value);
    }
  });

  const response = await fetch(url.toString(), {
    headers: {
      Authorization: `Bearer ${tokens.id_token}`,
    },
  });
  const bodyText = await response.text();
  const payload = bodyText ? JSON.parse(bodyText) : {};
  if (response.ok) {
    return payload;
  }
  const error = new Error(payload.message || "API request failed");
  error.statusCode = response.status;
  throw error;
}

async function postBootstrapLink() {
  const tokens = loadTokens();
  const response = await fetch(`${config.dashboardApiBaseUrl}/bootstrap-link`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${tokens.id_token}`,
    },
  });
  const bodyText = await response.text();
  const payload = bodyText ? JSON.parse(bodyText) : {};
  if (!response.ok) {
    throw new Error(payload.message || "bootstrap link failed");
  }
  return payload;
}

function renderSummary(summary) {
  const cards = [
    { label: "タスク総数", value: summary.taskCount },
    { label: "未完了タスク", value: summary.openTaskCount },
    { label: "家計簿件数", value: summary.financeEntryCount },
  ];
  summaryCards.innerHTML = cards
    .map(
      (card) => `
        <article class="summary-card">
          <p class="eyebrow">${card.label}</p>
          <strong>${card.value}</strong>
        </article>
      `
    )
    .join("");
}

function renderDefinitionList(items, targetElement, emptyText) {
  if (!items.length) {
    targetElement.innerHTML = `<article class="list-card"><p>${emptyText}</p></article>`;
    return;
  }
  targetElement.innerHTML = items.join("");
}

function renderTasks(tasks) {
  renderDefinitionList(
    tasks.map(
      (task) => `
        <article class="list-card">
          <p class="eyebrow">${task.status}</p>
          <h3>${task.title}</h3>
          <dl>
            <dt>期限</dt><dd>${formatTaskDateTime(task.dueDate)}</dd>
            <dt>説明</dt><dd>${task.description || "なし"}</dd>
            <dt>更新日時</dt><dd>${formatTaskDateTime(task.updatedAt)}</dd>
          </dl>
        </article>
      `
    ),
    tasksList,
    "タスクはまだありません。"
  );
}

function renderFinanceEntries(entries) {
  renderDefinitionList(
    entries.map(
      (entry) => `
        <article class="list-card">
          <p class="eyebrow">${entry.entryType}</p>
          <h3>${entry.amount} ${entry.currency}</h3>
          <dl>
            <dt>カテゴリ</dt><dd>${entry.category}</dd>
            <dt>取引相手</dt><dd>${entry.counterparty || "なし"}</dd>
            <dt>日時</dt><dd>${formatFinanceDateTime(entry.transactionAt)}</dd>
            <dt>備考</dt><dd>${entry.note || "なし"}</dd>
          </dl>
        </article>
      `
    ),
    financeList,
    "家計簿データはまだありません。"
  );
}

async function loadDashboardData() {
  const [summary, tasksResponse, financeResponse] = await Promise.all([
    apiRequest("/summary"),
    apiRequest("/tasks", {
      status: document.querySelector("#task-status-filter").value,
    }),
    apiRequest("/finance-entries", {
      entryType: document.querySelector("#finance-entry-type-filter").value,
      category: document.querySelector("#finance-category-filter").value.trim(),
      from: toIsoOrUndefined(document.querySelector("#finance-from-filter").value),
      to: toIsoOrUndefined(document.querySelector("#finance-to-filter").value),
    }),
  ]);

  renderSummary(summary);
  renderTasks(tasksResponse.tasks || []);
  renderFinanceEntries(financeResponse.financeEntries || []);
}

async function ensureDashboardLinkIfNeeded(error) {
  if (error.statusCode !== 403) {
    throw error;
  }
  if (!String(error.message || "").includes("identity link not found")) {
    throw error;
  }
  setMessage("初回ログインのためアカウント連携を作成しています。");
  await postBootstrapLink();
}

async function initializeDashboard() {
  if (!config.dashboardApiBaseUrl || !config.cognitoDomainBaseUrl || !config.cognitoClientId) {
    setMessage("フロントエンド設定が不足しています。", { warning: true });
    return;
  }

  try {
    await maybeExchangeAuthorizationCode();
  } catch (error) {
    console.error(error);
    setMessage(`ログイン処理に失敗しました: ${error.message}`, { warning: true });
    hideDashboardPanels();
    return;
  }

  const tokens = loadTokens();
  if (!tokens?.id_token) {
    authStatus.textContent = "未ログイン";
    authButton.textContent = "ログイン";
    authButton.onclick = () => beginLogin().catch((error) => setMessage(error.message, { warning: true }));
    hideDashboardPanels();
    setMessage("ログインするとダッシュボードを表示できます。");
    return;
  }

  authStatus.textContent = "ログイン済み";
  authButton.textContent = "ログアウト";
  authButton.onclick = logout;
  setMessage("アカウント連携とデータ読み込みを実行しています。");
  showDashboardPanels();

  try {
    await postBootstrapLink();
    await loadDashboardData();
    hideMessage();
  } catch (error) {
    try {
      await ensureDashboardLinkIfNeeded(error);
      await loadDashboardData();
      hideMessage();
    } catch (finalError) {
      console.error(finalError);
      setMessage(`ダッシュボードの読み込みに失敗しました: ${finalError.message}`, {
        warning: true,
      });
    }
  }
}

tasksFilterForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  await initializeDashboard();
});

financeFilterForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  await initializeDashboard();
});

initializeDashboard().catch((error) => {
  console.error(error);
  setMessage(`初期化に失敗しました: ${error.message}`, { warning: true });
});
