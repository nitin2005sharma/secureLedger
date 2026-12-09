import { byId, formatMoney, statusLabel, feedback, action, element, button, stateBadge, item, renderList, rowTime } from "./ui.js";
import { showMarkets } from "./markets.js";
import { renderAuditEvent } from "./audit.js";

let accountKey = sessionStorage.getItem("secureledger.account");
let reviewerKey = sessionStorage.getItem("secureledger.reviewer");
let user = null;
let mode = "account";
let activeView = "payments";
let currentDraft = "";
let reviewSection = "kyc";
let reviewSelection = null;
let reviewDetailKey = null;
let reviewLoad = 0;
let reviewCases = { activity: [], kyc: [], disputes: [] };
const reviewNotes = new Map();
const requestIds = new WeakMap();
const deviceId = localStorage.getItem("secureledger.device") || crypto.randomUUID();
localStorage.setItem("secureledger.device", deviceId);

async function api(path, { method = "GET", data, key = accountKey, raw = false } = {}) {
  const headers = {};
  if (key) headers.Authorization = `Bearer ${key}`;
  if (data && !(data instanceof FormData)) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {
    method, headers,
    body: headers["Content-Type"] ? JSON.stringify(data) : data,
  });
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    const detail = result.detail;
    const message = Array.isArray(detail)
      ? detail.map((item) => item.msg).join(" ")
      : detail || "The request could not be completed.";
    throw Object.assign(new Error(message), { status: response.status });
  }
  return raw ? response.blob() : response.json();
}

function submit(form, run) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.submitter || form.querySelector('button[type="submit"]');
    if (button.disabled) return;
    button.disabled = true;
    feedback();
    try {
      await run(new FormData(form));
    } catch (error) {
      feedback(error.message, true);
    } finally {
      button.disabled = button.hasAttribute("data-verified") && user?.kyc_status !== "VERIFIED";
    }
  });
}

async function postOnce(control, path, data, key = accountKey) {
  const fingerprint = JSON.stringify(data);
  const previous = requestIds.get(control);
  const id = previous?.fingerprint === fingerprint ? previous.id : crypto.randomUUID();
  requestIds.set(control, { fingerprint, id });
  try {
    const response = await api(path, { method: "POST", key, data: { ...data, request_id: id } });
    requestIds.delete(control);
    return response;
  } catch (error) {
    if (error.status && error.status < 500) requestIds.delete(control);
    throw error;
  }
}

function renderMode() {
  if (mode !== "account" || !user) byId("key-panel").open = false;
  byId("welcome").hidden = mode !== "account" || Boolean(user);
  if (!byId("welcome").hidden) showMarkets(api);
  byId("workspace").hidden = mode !== "account" || !user;
  byId("reviewer-login").hidden = mode !== "reviewer" || Boolean(reviewerKey);
  byId("reviewer").hidden = mode !== "reviewer" || !reviewerKey;
  byId("switch-mode").textContent = mode === "account" ? "Reviewer console" : "Account workspace";
  byId("sign-out").hidden = mode === "account" ? !user : !reviewerKey;
}

async function loadProfile(key = accountKey) {
  const profile = await api("/me", { key });
  user = profile;
  byId("greeting").textContent = profile.owner_name;
  byId("balance").textContent = formatMoney(profile.balance_paise);
  const verified = profile.kyc_status === "VERIFIED";
  const pending = profile.kyc_status === "PENDING";
  const status = {
    VERIFIED: "Your practice account is verified.",
    PENDING: "Your application is waiting for a reviewer.",
    REJECTED: "Your application was declined. You can submit it again.",
    UNSUBMITTED: "Verify your account to send payments or trade.",
  }[profile.kyc_status];
  byId("kyc-banner").hidden = verified || activeView === "verification";
  byId("kyc-banner-text").textContent = status;
  byId("kyc-options").hidden = verified || pending;
  byId("verification-status").textContent = [status, profile.kyc_note].filter(Boolean).join(" ");
  for (const control of document.querySelectorAll("[data-verified]")) control.disabled = !verified;
}

async function beginAccount(key) {
  await loadProfile(key);
  if (key !== accountKey) clearReviewer();
  accountKey = key;
  sessionStorage.setItem("secureledger.account", key);
  renderMode();
  await showAccountView("payments");
}

async function showAccountView(view) {
  activeView = view;
  for (const panel of document.querySelectorAll("[data-panel]")) panel.hidden = panel.id !== view;
  for (const control of document.querySelectorAll(".tabs button")) {
    control.setAttribute("aria-pressed", String(control.dataset.view === view));
  }
  await loadProfile();
  if (view === "history") await loadHistory();
  if (view === "trading") await Promise.all([loadAssets(), loadPortfolio()]);
}

function activityTitle(row) {
  if (row.product === "TRADE") return `${row.side === "BUY" ? "Buy" : "Sell"} ${row.quantity} ${row.symbol}`;
  if (row.product === "DEPOSIT") return "Practice funds added";
  return row.recipient === user?.account_id ? "Payment received" : "Payment sent";
}

function reviewActivityTitle(row) {
  return row.product === "TRANSFER" ? "Payment" : activityTitle(row);
}

async function openAudit(activityId) {
  const { activity, events, integrity } = await api(`/ledger/activity/${activityId}`, { key: reviewerKey });
  const title = reviewActivityTitle(activity);
  byId("audit-reference").value = activityId;
  byId("audit-summary").textContent =
    `${title} · ${formatMoney(activity.amount_paise)} · ${statusLabel(activity.status)}`;
  byId("audit-id").textContent = activityId;
  const status = byId("audit-integrity");
  status.dataset.check = integrity.ok ? "passed" : "failed";
  status.textContent = integrity.ok
    ? `Ledger integrity verified across ${integrity.entries} signed entries.`
    : `Ledger integrity check failed at entry #${integrity.broken_at}.`;
  byId("audit-events").replaceChildren(...(events.length
    ? events.map(renderAuditEvent)
    : [element("li", "No verified entries found for this activity.")]));
  byId("audit-dialog").showModal();
}

async function loadHistory() {
  const activityList = byId("activity-list");
  const disputeList = byId("dispute-list");
  activityList.textContent = "Loading transactions…";
  disputeList.textContent = "Loading disputes…";
  let records, disputes;
  try {
    [records, disputes] = await Promise.all([api("/activity"), api("/disputes")]);
  } catch (error) {
    activityList.textContent = "Could not load transactions. Select Activity to try again.";
    disputeList.textContent = "Could not load disputes.";
    throw error;
  }
  const disputed = new Set(disputes.map((row) => row.activity_id));
  renderList("activity-list", records, "No transactions yet.", (row) => {
    const node = item(`${activityTitle(row)} · ${formatMoney(row.amount_paise)}`, row.status);
    node.append(element("p", rowTime(row.created_at)));
    if (row.review_note) node.append(element("p", row.review_note));
    const actions = element("div", null, "actions");
    actions.append(button("Copy reference", async () => {
      await navigator.clipboard.writeText(row.activity_id);
      feedback("Activity reference copied.");
    }, "text-action"));
    if (row.product !== "DEPOSIT" && !disputed.has(row.activity_id)) {
      actions.append(button("Open dispute", async () => {
        const form = byId("dispute-form");
        form.reset();
        form.elements.activity_id.value = row.activity_id;
        form.hidden = false;
        form.elements.description.focus();
      }, "text-action"));
    }
    node.append(actions);
    return node;
  });
  renderList("dispute-list", disputes, "No disputes filed.", (row) => {
    const node = item(row.description, row.status);
    if (row.note) node.append(element("p", row.note));
    node.append(button("View complaint draft", async () => {
      const result = await api(`/disputes/${row.dispute_id}/draft`);
      currentDraft = result.draft;
      byId("draft-text").textContent = currentDraft;
      byId("draft-dialog").showModal();
    }, "text-action"));
    return node;
  });
}

async function loadAssets() {
  const select = byId("asset");
  if (!select.options.length) {
    const assets = await api("/market");
    select.replaceChildren(...assets.map((asset) =>
      new Option(`${asset.symbol} · ${asset.name} (${asset.market})`, asset.symbol)));
  }
  await loadQuote();
}

async function loadQuote() {
  const symbol = byId("asset").value;
  byId("quote").textContent = "Getting quote…";
  const quote = await api(`/market/${symbol}`);
  if (symbol !== byId("asset").value) return;
  const time = quote.as_of
    ? ` · ${quote.as_of.length === 10 ? quote.as_of : rowTime(quote.as_of)}`
    : "";
  byId("quote").textContent = quote.price_paise === null
    ? quote.source : `${formatMoney(quote.price_paise)} per unit · ${quote.source}${time}`;
}

async function loadPortfolio() {
  const assets = await api("/portfolio");
  renderList("portfolio", assets, "You do not hold any practice assets yet.", (row) => {
    const node = item(row.symbol);
    node.append(element("p", `${Number(row.quantity)} units`));
    return node;
  });
}

function reviewForm(path, options) {
  const form = element("form", null, "decision-form");
  const label = element("label", "Review note");
  const input = element("textarea");
  input.name = "note";
  input.required = true;
  input.minLength = 5;
  input.maxLength = 1000;
  input.rows = 3;
  input.value = reviewNotes.get(path) || "";
  input.addEventListener("input", () => reviewNotes.set(path, input.value));
  label.append(input);
  form.append(label);
  const buttons = element("div", null, "actions");
  for (const [name, data] of options) {
    const rejected = data.approved === false || data.status === "DISMISSED";
    const control = element("button", name, rejected ? "secondary decline" : null);
    control.type = "submit";
    control.value = JSON.stringify(data);
    buttons.append(control);
  }
  form.append(buttons);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const control = event.submitter || buttons.firstElementChild;
    for (const child of buttons.children) child.disabled = true;
    let saved = false;
    try {
      await api(path, { method: "POST", key: reviewerKey,
        data: { ...JSON.parse(control.value), note: input.value } });
      saved = true;
      reviewNotes.delete(path);
      await refreshReview();
      feedback("Review saved.");
    } catch (error) {
      feedback(saved ? "Review saved. Refresh the queues to load the updated case." : error.message, true);
    } finally {
      for (const child of buttons.children) child.disabled = saved;
    }
  });
  return form;
}

function reviewHeader(title, status, reference) {
  const node = element("div");
  const heading = element("div", null, "item-heading");
  heading.append(element("h2", title), stateBadge(status));
  node.append(heading, element("p", reference, "review-meta"));
  return node;
}

function renderIdentity(row) {
  const status = row.status || "PENDING";
  const node = reviewHeader(row.owner_name, status, `Account ID · ${row.account_id}`);
  if (row.created_at) node.append(element("p", `Account created · ${rowTime(row.created_at)}`));
  if (status === "UNSUBMITTED") {
    node.append(element("p", "This user has not submitted an identity application."));
    return node;
  }
  node.append(element("p", `Last identity update · ${rowTime(row.updated_at)}`));
  if (row.checks.sample) {
    node.append(element("p", "Fictional profile. No ID or selfie was uploaded."));
  } else {
    node.append(element("p", `Document name check: ${statusLabel(row.checks.document_name)}. Face check: ${statusLabel(row.checks.face_match)}.`));
  }
  if (status !== "PENDING") {
    if (row.note) node.append(element("h3", "Review note"), element("p", row.note));
    if (!row.checks.sample) node.append(element("p", "The ID and selfie were deleted after review."));
    return node;
  }
  if (!row.checks.sample) {
    const photos = element("div", null, "photos");
    const view = button("View ID and selfie", async () => {
      const labels = ["document", "selfie"];
      const images = await Promise.all(labels.map((name) =>
        api(`/review/kyc/${row.account_id}/${name}`, { key: reviewerKey, raw: true })));
      for (const [index, image] of images.entries()) {
        const imageTag = element("img");
        const url = URL.createObjectURL(image);
        imageTag.onload = imageTag.onerror = () => URL.revokeObjectURL(url);
        imageTag.alt = `Submitted sample ${labels[index]}`;
        imageTag.src = url;
        photos.append(imageTag);
      }
      view.remove();
    }, "text-action");
    node.append(view, photos);
  }
  node.append(reviewForm(`/review/kyc/${row.account_id}`, [
    ["Verify account", { approved: true }], ["Decline", { approved: false }],
  ]));
  return node;
}

const modelSignalLabels = {
  amount: "Transaction amount",
  log1p_amount: "Log-scaled amount",
  is_new_beneficiary: "First-time recipient",
  beneficiary_age_hours: "Recipient relationship age (hours, capped)",
  sender_txn_count_1h: "Earlier attempts in the last hour",
  sender_txn_count_24h: "Earlier attempts in the last 24 hours",
  sender_cumulative_amount_24h: "Attempted amount in the last 24 hours",
  amount_zscore_sender_hist: "Amount deviation from sender history",
  device_is_new: "First use of this device",
  beneficiary_fan_in_10min: "Distinct senders in the last 10 minutes",
};

const tradeSignalLabels = {
  is_new_beneficiary: "First trade in this asset",
  beneficiary_age_hours: "Asset history age (hours, capped)",
  beneficiary_fan_in_10min: "Accounts trading this asset in the last 10 minutes",
};

function modelSignalValue(signal) {
  if (["is_new_beneficiary", "device_is_new"].includes(signal.feature)) {
    return signal.value ? "Yes" : "No";
  }
  if (["amount", "sender_cumulative_amount_24h"].includes(signal.feature)) {
    return formatMoney(signal.value * 100);
  }
  return signal.value.toLocaleString("en-IN", { maximumFractionDigits: 3 });
}

function renderInvestigation(row) {
  const section = element("section", null, "investigation");
  section.append(element("h3", "RAG investigation"),
    element("p", "Recorded signals → Similar fictional cases → Cited summary", "review-meta"));

  const references = element("details");
  if (row.reference_cases.length) {
    const examples = element("ul");
    for (const example of row.reference_cases) {
      const entry = element("li", `${example.id} · ${example.summary}`);
      if (example.matched_codes?.length) {
        entry.append(element("small",
          `Matched signals · ${example.matched_codes.map(statusLabel).join(", ")}`, "review-meta"));
      }
      examples.append(entry);
    }
    references.append(element("summary", "Retrieved reference cases"), examples);
    section.append(references);
  } else {
    section.append(element("p", "The reference library has no matching cases."));
  }

  const output = element("div", null, "investigation-output");
  output.setAttribute("aria-live", "polite");
  output.hidden = true;
  function show(result) {
    const generated = result.source === "Ollama";
    const model = result.model ? ` · ${result.model}` : "";
    output.replaceChildren(
      element("strong", generated ? `Generated by Ollama${model}` : "Recorded template explanation"),
      element("p", result.summary),
    );
    if (result.case_ids?.length) {
      output.append(element("p", `Cited cases · ${result.case_ids.join(", ")}`, "review-meta"));
    }
    references.open = generated;
    output.hidden = false;
  }

  const generate = button("Generate RAG summary", async () => {
    generate.textContent = "Generating summary…";
    try {
      const result = await api(`/review/activity/${row.activity_id}/summary`, {
        method: "POST", key: reviewerKey,
      });
      if (result.source === "Ollama") row.generated_summary = result;
      show(result);
    } finally {
      generate.textContent = "Generate RAG summary";
    }
  });
  const actions = element("div", null, "actions");
  actions.append(generate, button("View audit trail", () => openAudit(row.activity_id)));
  section.append(actions, output);
  if (row.generated_summary) show(row.generated_summary);
  return section;
}

function renderRisk(row) {
  const node = reviewHeader(`${reviewActivityTitle(row)} · ${formatMoney(row.amount_paise)}`, row.status,
    `Activity ${row.activity_id} · ${rowTime(row.created_at)}`);
  const facts = element("dl");
  for (const [label, value] of [["Screening decision", row.action], ["Model score", row.risk_score.toFixed(3)]]) {
    const fact = element("div");
    fact.append(element("dt", label), element("dd", value));
    facts.append(fact);
  }
  node.append(facts, element("h3", "Signals that raised the score"));
  if (row.evidence.length) {
    const signals = element("ul", null, "model-signals");
    for (const signal of row.evidence) {
      const tradeLabel = row.product === "TRADE" ? tradeSignalLabels[signal.feature] : undefined;
      const label = tradeLabel || modelSignalLabels[signal.feature] || signal.feature;
      const entry = element("li");
      entry.append(element("span", label), element("strong", modelSignalValue(signal)),
        element("small", `SHAP +${signal.shap_value}`));
      signals.append(entry);
    }
    node.append(signals);
  } else {
    node.append(element("p", "No individual signal had a positive contribution."));
  }
  const explanation = element("details");
  explanation.append(element("summary", "Recorded explanation"), element("p", row.analyst_summary));
  node.append(explanation, renderInvestigation(row));
  if (row.status === "PENDING") {
    node.append(reviewForm(`/review/activity/${row.activity_id}`, [
      ["Approve", { approved: true }], ["Decline", { approved: false }],
    ]));
  } else if (row.review_note) {
    node.append(element("h3", "Last reviewer note"), element("p", row.review_note));
  }
  return node;
}

function renderDispute(row) {
  const node = reviewHeader("Dispute", row.status, `Reference ${row.dispute_id} · ${rowTime(row.created_at)}`);
  node.append(element("h3", "Reported issue"), element("p", row.description));
  const actions = element("div", null, "actions");
  actions.append(button("View linked audit trail", () => openAudit(row.activity_id)));
  node.append(actions);
  if (row.note) {
    node.append(element("h3", "Last reviewer note"), element("p", row.note));
  }
  if (["OPEN", "IN_REVIEW"].includes(row.status)) {
    const options = [["Resolve", { status: "RESOLVED" }], ["Dismiss", { status: "DISMISSED" }]];
    if (row.status === "OPEN") options.unshift(["Start review", { status: "IN_REVIEW" }]);
    node.append(reviewForm(`/review/disputes/${row.dispute_id}`, options));
  }
  return node;
}

const reviewSections = {
  activity: {
    title: "Flagged activity", placeholder: "Amount, action, or reference", empty: "No flagged activity.",
    summarize: (row) => ({ id: row.activity_id, title: `${reviewActivityTitle(row)} · ${formatMoney(row.amount_paise)}`,
      status: row.status, meta: `${row.action} · ${rowTime(row.created_at)}`,
      search: [row.account_id, row.recipient, row.amount_paise / 100, statusLabel(row.action)],
      open: row.status === "PENDING" }),
    render: renderRisk,
  },
  kyc: {
    title: "User identities", placeholder: "Name or account ID", empty: "No accounts yet.",
    summarize: (row) => ({ id: row.account_id, title: row.owner_name, status: row.status || "PENDING",
      meta: row.account_id, search: [], open: !row.status || row.status === "PENDING" }),
    render: renderIdentity,
  },
  disputes: {
    title: "Disputes", placeholder: "Description or reference", empty: "No disputes filed.",
    summarize: (row) => ({ id: row.dispute_id, title: row.description, status: row.status,
      meta: rowTime(row.created_at), search: [row.activity_id, row.account_id],
      open: ["OPEN", "IN_REVIEW"].includes(row.status) }),
    render: renderDispute,
  },
};

function selectReviewSection(section, caseId = null) {
  if (reviewSection === section && !caseId) return;
  reviewSection = section;
  reviewSelection = caseId;
  byId("review-search").value = "";
  byId("review-filter").value = "all";
  byId("identity-filter").value = "all";
  renderReview();
}

function renderReview(refreshDetails = false) {
  for (const control of document.querySelectorAll("[data-review-section]")) {
    control.setAttribute("aria-pressed", String(control.dataset.reviewSection === reviewSection));
  }
  const ledger = reviewSection === "ledger";
  byId("review-workspace").hidden = ledger;
  byId("review-ledger").hidden = !ledger;
  if (ledger) return;

  const section = reviewSections[reviewSection];
  const rows = reviewCases[reviewSection];
  const search = byId("review-search");
  const query = search.value.trim().toLowerCase();
  const identities = reviewSection === "kyc";
  const status = byId(identities ? "identity-filter" : "review-filter").value;
  byId("review-list-title").textContent = section.title;
  search.placeholder = section.placeholder;
  byId("review-filter-group").hidden = identities;
  byId("identity-filter-group").hidden = !identities;

  const matches = rows.map((row) => ({ row, ...section.summarize(row) })).filter((item) => {
    if (identities && status !== "all" && item.status !== status) return false;
    if ((status === "open" && !item.open) || (status === "closed" && item.open)) return false;
    return [item.id, item.title, item.status, item.meta, ...item.search]
      .join(" ").toLowerCase().includes(query);
  });
  const selected = matches.find((item) => item.id === reviewSelection) || matches[0];
  reviewSelection = selected?.id || null;
  const noun = identities ? "account" : "case";
  byId("review-list-count").textContent = !identities && rows.length === 100
    ? `${matches.length} of ${rows.length} loaded cases`
    : `${matches.length} ${noun}${matches.length === 1 ? "" : "s"}`;
  byId("review-list").replaceChildren(...matches.map((item) => {
    const listItem = element("li");
    const control = element("button");
    const heading = element("span", null, "item-heading");
    heading.append(element("span", item.title, "review-row-title"), stateBadge(item.status));
    control.type = "button";
    control.setAttribute("aria-pressed", String(item.id === reviewSelection));
    control.append(heading, element("span", item.meta, "review-meta"));
    control.addEventListener("click", () => {
      reviewSelection = item.id;
      renderReview();
      const focusTarget = matchMedia("(max-width: 700px)").matches
        ? byId("review-case")
        : byId("review-list").querySelector('button[aria-pressed="true"]');
      focusTarget?.focus();
    });
    listItem.append(control);
    return listItem;
  }));

  const detailKey = `${reviewSection}:${reviewSelection}`;
  if (!refreshDetails && reviewDetailKey === detailKey) return;
  reviewDetailKey = detailKey;
  const content = selected ? section.render(selected.row)
    : element("p", rows.length ? "No cases match your search or filter." : section.empty);
  byId("review-case").replaceChildren(content);
}

const reviewScope = byId("review-scope");

function resetReviewView() {
  reviewLoad++;
  reviewCases = { activity: [], kyc: [], disputes: [] };
  reviewSection = "kyc";
  reviewSelection = reviewDetailKey = null;
  byId("review-search").value = "";
  byId("review-filter").value = "all";
  byId("identity-filter").value = "all";
  byId("demo-scenario").hidden = true;
  for (const name of Object.keys(reviewSections)) byId(name + "-count").textContent = "–";
  document.querySelector('[data-review-section="activity"]').hidden = Boolean(reviewScope.value);
  byId("queue-hint").textContent = "Counts show pending cases.";
  renderReview(true);
  byId("review-case").textContent = "Loading accounts…";
}

function startReview() {
  reviewScope.replaceChildren(new Option("All accounts", ""));
  if (user) {
    reviewScope.add(new Option(`Current account · ${user.owner_name} · ${user.account_id}`, user.account_id), 0);
    reviewScope.value = user.account_id;
  }
  resetReviewView();
}

reviewScope.addEventListener("change", () => {
  resetReviewView();
  refreshReview().catch((error) => feedback(error.message, true));
});

async function refreshReview(key = reviewerKey) {
  const load = ++reviewLoad;
  const account = reviewScope.value;
  const queues = await Promise.all(
    Object.keys(reviewSections).map(async (name) => {
      const params = new URLSearchParams();
      if (name === "kyc") params.set("include_all", "true");
      if (account) params.set("account_id", account);
      return [name, await api(`/review/${name}?${params}`, { key })];
    }),
  ).catch((error) => {
    if (load === reviewLoad && !reviewSelection) byId("review-case").textContent = "Could not load cases. Refresh queues to try again.";
    throw error;
  });
  if (load !== reviewLoad) return;
  reviewCases = Object.fromEntries(queues);
  const noFlags = Boolean(account) && reviewCases.activity.length === 0;
  document.querySelector('[data-review-section="activity"]').hidden = noFlags;
  byId("queue-hint").textContent = noFlags
    ? "No flagged activity for this account. Counts show pending cases."
    : "Counts show pending cases.";
  if (noFlags && reviewSection === "activity") selectReviewSection("kyc");
  for (const [name, rows] of queues) {
    const count = rows.filter((row) => reviewSections[name].summarize(row).open).length;
    byId(`${name}-count`).textContent = name !== "kyc" && count === 100 ? "100+" : count;
  }
  renderReview(true);
}

function showDemoScenario(demo) {
  byId("demo-balance").textContent = `Sender balance at setup · ${formatMoney(demo.balance_at_setup_paise)}`;
  byId("demo-links").replaceChildren(
    button("Completed payment", () => openAudit(demo.completed_payment_id)),
    button("Held payment", () => selectReviewSection("activity", demo.held_payment_id)),
    button("Open dispute", () => selectReviewSection("disputes", demo.dispute_id)),
  );
  byId("demo-scenario").hidden = false;
}

submit(byId("create-account"), async (form) => {
  const account = await api("/accounts", { method: "POST", data: Object.fromEntries(form), key: null });
  await beginAccount(account.access_key);
  byId("create-account").reset();
  byId("key-panel").open = true;
  feedback("Account created. Save your access key before signing out.");
});
submit(byId("account-login"), async (form) => {
  await beginAccount(form.get("key").trim());
  byId("account-login").reset();
});
submit(byId("admin-login"), async (form) => {
  const key = form.get("key").trim();
  await refreshReview(key);
  reviewerKey = key;
  sessionStorage.setItem("secureledger.reviewer", key);
  byId("admin-login").reset();
  renderMode();
});
action(byId("switch-mode"), async () => {
  mode = mode === "account" ? "reviewer" : "account";
  if (mode === "reviewer") startReview();
  renderMode();
  if (mode === "reviewer" && reviewerKey) await refreshReview();
  if (mode === "account" && user) await showAccountView(activeView);
});
function clearReviewer() {
  reviewerKey = null;
  sessionStorage.removeItem("secureledger.reviewer");
  reviewLoad++;
  reviewCases = { activity: [], kyc: [], disputes: [] };
  reviewNotes.clear();
  reviewSelection = reviewDetailKey = null;
  byId("review-case").replaceChildren();
  byId("review-list").replaceChildren();
  byId("ledger-result").textContent = "";
  byId("ledger-message").hidden = true;
  byId("ledger-details").hidden = true;
  byId("ledger-details").open = false;
  byId("audit-lookup").reset();
  byId("audit-id").textContent = "";
  byId("audit-events").replaceChildren();
  byId("audit-summary").textContent = "";
  byId("demo-scenario").hidden = true;
  byId("demo-links").replaceChildren();
  requestIds.delete(byId("setup-demo"));
}

action(byId("sign-out"), async () => {
  clearReviewer();
  if (mode === "account") {
    sessionStorage.removeItem("secureledger.account");
    // Discard the old page and its pending requests before another user signs in.
    document.body.hidden = true;
    window.location.reload();
    return;
  }
  renderMode();
});
action(byId("copy-id"), async () => {
  await navigator.clipboard.writeText(user.account_id);
  feedback("Account ID copied.");
});
const savedKey = byId("saved-key");
const copyStatus = byId("copy-status");
byId("key-panel").addEventListener("toggle", () => {
  savedKey.type = "password";
  savedKey.value = byId("key-panel").open ? accountKey || "" : "";
  byId("show-key").textContent = "Show key";
  copyStatus.textContent = "";
});

byId("show-key").addEventListener("click", () => {
  const reveal = savedKey.type === "password";
  savedKey.type = reveal ? "text" : "password";
  byId("show-key").textContent = reveal ? "Hide key" : "Show key";
  copyStatus.textContent = reveal ? "Press Ctrl+C or use Copy from the selection menu." : "";
  if (reveal) {
    savedKey.focus();
    savedKey.select();
  }
});

action(byId("copy-key"), async () => {
  if (!accountKey) return;
  try {
    await navigator.clipboard.writeText(accountKey);
    copyStatus.textContent = "Access key copied.";
  } catch {
    if (savedKey.type === "password") {
      copyStatus.textContent = "Automatic copy failed. Choose Show key to copy it manually.";
    } else {
      savedKey.focus();
      savedKey.select();
      copyStatus.textContent = "Automatic copy failed. Press Ctrl+C or use the selection menu.";
    }
  }
});
for (const control of document.querySelectorAll("[data-view]")) {
  action(control, () => showAccountView(control.dataset.view));
}

action(byId("sample-kyc"), async () => {
  await api("/kyc/sample", { method: "POST" });
  await loadProfile();
  feedback("Fictional profile submitted for review.");
});
submit(byId("kyc-form"), async (data) => {
  await api("/kyc", { method: "POST", data });
  byId("kyc-form").reset();
  await loadProfile();
  feedback("Images submitted for review.");
});
submit(byId("deposit"), async (data) => {
  const form = byId("deposit");
  const result = await postOnce(form, `/accounts/${user.account_id}/deposit`, Object.fromEntries(data));
  await loadProfile();
  feedback(result.customer_message);
});
submit(byId("transfer"), async (data) => {
  const form = byId("transfer");
  const result = await postOnce(form, "/transfers", {
    ...Object.fromEntries(data), from_account: user.account_id, device_id: deviceId,
  });
  form.reset();
  await loadProfile();
  feedback(result.customer_message);
});
submit(byId("trade"), async (data) => {
  const result = await postOnce(byId("trade"), "/trades", { ...Object.fromEntries(data), device_id: deviceId });
  await Promise.all([loadProfile(), loadPortfolio()]);
  feedback(result.customer_message);
});
byId("asset").addEventListener("change", () => loadQuote().catch((error) => feedback(error.message, true)));
submit(byId("dispute-form"), async (data) => {
  await api("/disputes", { method: "POST", data: Object.fromEntries(data) });
  byId("dispute-form").hidden = true;
  await loadHistory();
  feedback("Dispute filed.");
});
action(byId("download-draft"), async () => {
  const link = element("a");
  link.href = URL.createObjectURL(new Blob([currentDraft], { type: "text/plain" }));
  link.download = "secureledger-complaint.txt";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
});
action(byId("refresh-review"), () => refreshReview());
action(byId("setup-demo"), async () => {
  const demo = await postOnce(byId("setup-demo"), "/review/demo", {}, reviewerKey);
  reviewScope.value = "";
  resetReviewView();
  showDemoScenario(demo);
  try {
    await refreshReview();
    selectReviewSection("activity", demo.held_payment_id);
    feedback("Showing all accounts for the reviewer demo.");
  } catch {
    feedback("Demo cases created. Refresh the queues to load them.", true);
  }
});
for (const control of document.querySelectorAll("[data-review-section]")) {
  action(control, () => selectReviewSection(control.dataset.reviewSection));
}
byId("review-search").addEventListener("input", () => renderReview());
byId("identity-filter").addEventListener("change", () => renderReview());
byId("review-filter").addEventListener("change", () => renderReview());
submit(byId("audit-lookup"), async (data) => openAudit(data.get("activity_id")));

function showLedgerResult(result, message, error = false) {
  const status = byId("ledger-message");
  status.textContent = message;
  status.dataset.error = error;
  status.hidden = false;
  byId("ledger-result").textContent = JSON.stringify(result, null, 2);
  byId("ledger-details").hidden = false;
}

action(byId("verify-ledger"), async () => {
  const result = await api("/ledger/verify", { key: reviewerKey });
  showLedgerResult(result, result.ok ? `Verified ${result.entries} signed entries.`
    : `Ledger integrity check failed at entry #${result.broken_at}.`, !result.ok);
});
action(byId("checkpoint"), async () => {
  const result = await api("/ledger/checkpoint", { method: "POST", key: reviewerKey });
  showLedgerResult(result, result.message || `Checkpoint created for entries #${result.from_seq}–#${result.to_seq}.`);
});

if (accountKey) {
  try {
    await beginAccount(accountKey);
  } catch (error) {
    if (error.status === 401) {
      accountKey = null;
      sessionStorage.removeItem("secureledger.account");
    }
    feedback(error.message, true);
  }
}
renderMode();
