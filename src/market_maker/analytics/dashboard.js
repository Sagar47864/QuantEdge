import { colors, number, format, dollars, lines, scatter } from "./charts.js";

const byId = id => document.getElementById(id);
const setText = (id, value) => { byId(id).textContent = value; };
const baselineId = "fixed_spread_baseline";
const completeId = "complete_toxicity_aware";
const names = {
  [baselineId]: "Fixed spread", [completeId]: "Full strategy", inventory_aware: "Inventory aware",
  microprice_imbalance: "Microprice + imbalance", ablation_no_toxicity: "Without toxicity",
  ablation_no_imbalance: "Without imbalance", ablation_no_volatility: "Without volatility",
  ablation_no_inventory: "Without inventory"
};
const title = value => typeof value === "string" ? (names[value] ?? value.replaceAll("_", " ").replace(/^./, ch => ch.toUpperCase())) : "—";
const list = value => Array.isArray(value) ? value.filter(row => row && typeof row === "object") : [];
const pct = value => number(value) === null ? "—" : format(number(value) * 100, 4) + "%";
const basis = value => number(value) === null ? "—" : format(number(value) * 10000, 4) + " bp";
const tone = value => number(value) > 0 ? "pos" : number(value) < 0 ? "neg" : "";

let run, baseline, benchmark, benchmarkError, databasePath, selectedCell, replayOptions;
let traceRows = [], fills = [], captchaId, authMode = "signin", signedIn = false;
let busy = false, page = "market", authEpoch = 0;
let returnPage = "market";
let outputUrl, fillsUrl;

function element(tag, value, css) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  if (css) node.className = css;
  return node;
}

function errorAt(id, message) {
  setText(id, message);
  byId(id).hidden = !message;
}

async function api(path, payload) {
  const response = await fetch(path, payload === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
  });
  const data = await response.json();
  if (!response.ok) throw Object.assign(new Error(data.error), { status: response.status });
  return data;
}

async function captcha() {
  const epoch = authEpoch;
  captchaId = null;
  setText("captcha-prompt", "Loading question…");
  byId("auth-submit").disabled = true;
  byId("new-captcha").disabled = true;
  try {
    const data = await api("/api/auth/captcha");
    if (epoch !== authEpoch) return;
    captchaId = data.challenge_id;
    setText("captcha-prompt", data.prompt);
    byId("captcha-answer").value = "";
  } catch (error) {
    if (epoch === authEpoch) errorAt("auth-error", error.message);
  } finally {
    if (epoch === authEpoch) {
      byId("new-captcha").disabled = false;
      byId("auth-submit").disabled = !captchaId;
    }
  }
}

const authPages = {
  signin: ["Sign in", "Access the research dashboard on this computer.", "Sign in"],
  signup: ["Create your local account", "Choose a username and a password of at least 12 characters. Local accounts share this simulation workspace.", "Create account"],
  "reset-password": ["Reset your password", "Use your username and a local reset code to choose a new password of at least 12 characters.", "Reset password"]
};

function updateResetCommand() {
  const username = byId("username").value;
  // Only put a validated account name in the copyable shell command.
  const argument = /^[A-Za-z0-9_.-]{3,32}$/.test(username) ? username : "USERNAME";
  setText("reset-command", ".\\.venv\\Scripts\\python.exe -m market_maker.main --reset-code=" + argument);
}

byId("username").addEventListener("input", updateResetCommand);

function showAuth(mode, message = "") {
  const fromPage = location.hash.slice(1);
  if (["market", "executions", "benchmark"].includes(fromPage)) returnPage = fromPage;
  authEpoch++;
  signedIn = false;
  run = baseline = benchmark = replayOptions = selectedCell = null;
  traceRows = fills = [];
  if (outputUrl) URL.revokeObjectURL(outputUrl);
  if (fillsUrl) URL.revokeObjectURL(fillsUrl);
  outputUrl = fillsUrl = null;
  authMode = mode;
  const reset = mode === "reset-password", newPassword = mode !== "signin";
  const [heading, description, submit] = authPages[mode];
  if (location.hash !== "#" + mode) history.replaceState(null, "", "#" + mode);
  byId("workspace").hidden = true;
  byId("auth").hidden = false;
  byId("auth-form").reset();
  byId("auth-links").inert = false;
  byId("auth-links").querySelectorAll("a").forEach(link => { link.hidden = link.hash === "#" + mode; });
  byId("confirm-row").hidden = !newPassword;
  byId("confirmation").required = newPassword;
  byId("reset-fields").hidden = !reset;
  byId("reset-code").required = reset;
  byId("password").minLength = newPassword ? 12 : 1;
  byId("password").autocomplete = newPassword ? "new-password" : "current-password";
  byId("auth-notice").hidden = true;
  setText("password-label", reset ? "New password" : "Password");
  setText("auth-title", heading);
  setText("auth-description", description);
  setText("auth-submit", submit);
  updateResetCommand();
  errorAt("auth-error", message);
  void captcha();
}

byId("new-captcha").addEventListener("click", captcha);
byId("auth-form").addEventListener("submit", async event => {
  event.preventDefault();
  const fields = {
    username: byId("username").value, password: byId("password").value,
    captcha_id: captchaId, captcha_answer: byId("captcha-answer").value.trim()
  };
  if (authMode !== "signin") {
    fields.confirm_password = byId("confirmation").value;
    if (fields.confirm_password !== fields.password) return errorAt("auth-error", "The passwords do not match.");
  }
  if (authMode === "reset-password") fields.reset_code = byId("reset-code").value.trim();
  const epoch = authEpoch;
  const endpoint = { signin: "login", signup: "signup", "reset-password": "reset" }[authMode];
  byId("auth-submit").disabled = true;
  byId("new-captcha").disabled = true;
  byId("auth-links").inert = true;
  errorAt("auth-error", "");
  try {
    const session = await api("/api/auth/" + endpoint, fields);
    if (epoch !== authEpoch) return;
    if (endpoint === "reset") {
      showAuth("signin");
      byId("username").value = fields.username;
      setText("auth-notice", "Password updated. Sign in with your new password.");
      byId("auth-notice").hidden = false;
      byId("password").focus();
      return;
    }
    byId("auth-form").reset();
    await showWorkspace(session.username);
  } catch (error) {
    if (epoch !== authEpoch) return;
    byId("auth-links").inert = false;
    errorAt("auth-error", error.message);
    await captcha();
  }
});

byId("logout").addEventListener("click", async () => {
  try {
    await api("/api/auth/logout", {});
    showAuth("signin");
  } catch (error) {
    errorAt("run-error", error.message);
  }
});

async function showWorkspace(username) {
  const epoch = ++authEpoch;
  signedIn = true;
  if (Object.hasOwn(authPages, location.hash.slice(1))) history.replaceState(null, "", "#" + returnPage);
  byId("auth").hidden = true;
  byId("workspace").hidden = false;
  setText("account-name", username);
  setText("run-context", "Loading trace");
  byId("download-run").hidden = true;
  byId("download-benchmark").hidden = true;
  refreshPage();
  startRequest();
  try {
    const [saved, options, evaluation] = await Promise.allSettled([
      api("/api/run"), api("/api/replay/options"), api("/api/benchmark")
    ]);
    if (epoch !== authEpoch) return;
    if (options.status === "fulfilled") {
      replayOptions = options.value;
      fillOptions("scenario", replayOptions.scenarios, "regime_change");
      fillOptions("variant", replayOptions.variants, completeId);
      byId("events").max = replayOptions.maximum_events;
    }
    benchmark = evaluation.status === "fulfilled" ? evaluation.value : null;
    benchmarkError = evaluation.status === "rejected" ? evaluation.reason.message : "";
    byId("download-benchmark").hidden = !benchmark;
    if (saved.status === "fulfilled") assignRun(saved.value);
    else {
      setText("run-context", "No saved trace");
      handleError(saved.reason);
      renderPage();
    }
  } finally {
    if (epoch === authEpoch) endRequest();
  }
}

function fillOptions(id, options, defaultValue) {
  byId(id).replaceChildren(...options.map(value => new Option(title(value), value)));
  byId(id).value = defaultValue;
}

function refreshPage() {
  const requested = location.hash.slice(1);
  page = ["market", "executions", "benchmark"].includes(requested) ? requested : "market";
  document.querySelectorAll(".page").forEach(section => { section.hidden = section.id !== page; });
  document.querySelectorAll("nav a").forEach(link => {
    if (link.hash === "#" + page) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  renderPage();
}

window.addEventListener("hashchange", () => {
  if (signedIn) return refreshPage();
  const requested = location.hash.slice(1);
  showAuth(Object.hasOwn(authPages, requested) ? requested : "signin");
});
let width = window.innerWidth;
window.addEventListener("resize", () => {
  if (width === window.innerWidth) return;
  width = window.innerWidth;
  renderPage();
});

function renderedRows(report) {
  return list(report?.timeseries).filter(row => number(row.elapsed_ms) !== null)
    .sort((first, second) => number(first.elapsed_ms) - number(second.elapsed_ms));
}

function assignRun(selected, reference = null) {
  run = selected;
  baseline = reference;
  traceRows = renderedRows(run);
  const markouts = new Map(list(run.markouts).map(item => [item.execution_id, number(item.signed_markout_fraction)]));
  fills = list(run.executions).map(item => {
    const quantity = number(item.quantity), capture = number(item.spread_capture), markout = markouts.get(item.execution_id);
    return {
      ...item, capture: quantity > 0 && capture !== null ? capture / quantity : null,
      markout: markout == null ? null : markout * 10000
    };
  }).sort((first, second) => (number(first.elapsed_ms) ?? Infinity) - (number(second.elapsed_ms) ?? Infinity));
  setText("run-context", [title(run.scenario), title(run.variant), "Seed " + format(run.seed, 0), format(run.events, 0) + " events"].join(" · "));
  if (replayOptions?.scenarios.includes(run.scenario)) byId("scenario").value = run.scenario;
  if (replayOptions?.variants.includes(run.variant)) byId("variant").value = run.variant;
  if (Number.isSafeInteger(run.seed)) byId("seed").value = run.seed;
  if (run.events >= 10 && run.events <= Number(byId("events").max)) byId("events").value = run.events;
  const last = Math.max(0, traceRows.length - 1);
  byId("window-start").max = byId("window-end").max = last;
  byId("window-start").value = 0;
  byId("window-end").value = last;
  byId("download-run").hidden = false;
  if (outputUrl) URL.revokeObjectURL(outputUrl);
  outputUrl = fileUrl(JSON.stringify(run, null, 2) + "\n", "application/json");
  byId("download-run").href = outputUrl;
  errorAt("run-error", "");
  renderPage();
}

function fileUrl(contents, type) {
  return URL.createObjectURL(new Blob([contents], { type }));
}

function statCards(id, entries) {
  const container = byId(id);
  container.replaceChildren(...entries.map(([label, value, detail, css]) => {
    const card = element("div", undefined, "stat");
    card.append(element("span", label), element("strong", value, css), element("small", detail));
    return card;
  }));
}

function keyValues(id, pairs) {
  byId(id).replaceChildren(...pairs.flatMap(([label, value]) => [
    element("dt", label), element("dd", value ?? "—")
  ]));
}

const line = (key, label, color, extras = {}) => ({ key, label, color, ...extras });
const chart = (id, rows, series, options) => lines(byId(id), rows, series, options);
const metric = (key, label, color) => line(key, label, color, { scale: 10000 });
const bpLabel = value => format(value, 3) + " bp";

function renderMarket() {
  statCards("market-stats", run ? [
    ["Net P&L", dollars(run.net_pnl_after_fees), "After simulated fees", tone(run.net_pnl_after_fees)],
    ["Simulated fills", format(run.fills, 0), "Venue executions"],
    ["Quote uptime", pct(run.quote_uptime_fraction), run.trace_schema_version === 1 ? "Legacy metric" : "Events with resting quotes"],
    ["Max drawdown", basis(run.maximum_drawdown_fraction), "Peak to trough"]
  ] : []);
  const start = Number(byId("window-start").value), end = Number(byId("window-end").value);
  const shown = traceRows.slice(start, end + 1);
  setText("window-label", shown.length ? "Rows " + (start + 1) + "–" + (end + 1) + " / " + traceRows.length : "No trace");
  const actual = [
    line("active_bid_price", "Resting bid", colors.green, { step: true }),
    line("active_ask_price", "Resting ask", colors.red, { step: true })
  ];
  const target = [
    line("target_bid_price", "Target bid", colors.green, { dash: "4 3" }),
    line("target_ask_price", "Target ask", colors.red, { dash: "4 3" })
  ];
  const signals = [
    line("microprice", "Microprice", colors.blue),
    line("fair_value", "Fair value", colors.amber, { dash: "4 3" }),
    line("reservation_price", "Reservation price", colors.violet)
  ];
  const mode = byId("quote-view").value;
  const quotes = { venue: actual, target, value: signals, all: [...actual, ...target, ...signals] };
  chart("price-chart", shown.map(row => row.terminal_settlement ? { elapsed_ms: row.elapsed_ms, terminal_settlement: true } : row),
    [line("mid_price", "Market mid", colors.ink), ...quotes[mode]], { title: "Market and quote prices", fills, height: 294, format: v => format(v, 3) });
  const baselinePath = new Map(renderedRows(baseline).map(row => [number(row.elapsed_ms), row.net_pnl]));
  const equity = shown.map(row => ({ ...row, baseline: baselinePath.get(number(row.elapsed_ms)) }));
  chart("pnl-chart", equity, [
    line("net_pnl", run ? title(run.variant) : "Net P&L", colors.violet),
    line("baseline", "Fixed spread", colors.gray, { dash: "6 3" })
  ], { title: "Net P and L comparison", zero: true, height: 294, format: dollars });
  const result = number(run?.net_pnl_after_fees), reference = number(baseline?.net_pnl_after_fees);
  setText("baseline-note", result !== null && reference !== null
    ? "Full run difference vs. fixed spread: " + dollars(result - reference) + ". Both runs use the same market events and venue settings."
    : run?.variant === baselineId ? "The active strategy is the fixed spread baseline."
    : "Run a replay to compare this strategy with fixed spread.");
}

function filteredFills() {
  const side = byId("fill-filter").value;
  return side === "all" ? fills : fills.filter(fill => fill.side === side);
}

function renderFills() {
  const selected = filteredFills();
  setText("fill-count", selected.length + " of " + fills.length + " simulated fills shown");
  setText("fill-note", "Negative signed markout means price moved against the fill. " +
    (selected.length - selected.filter(fill => fill.markout !== null).length) + " without a matured markout.");
  byId("download-fills").disabled = !selected.length;
  scatter(byId("fill-chart"), selected);
  const body = byId("fills-body");
  body.replaceChildren();
  if (!selected.length) {
    const row = element("tr"), cell = element("td", "No fills match this view.", "empty");
    cell.colSpan = 8;
    row.append(cell);
    body.append(row);
    return;
  }
  for (const fill of selected) {
    const row = element("tr");
    row.append(
      element("td", fill.execution_id ?? "—"), element("td", title(fill.side), fill.side === "buy" ? "pos" : "neg"),
      element("td", format(fill.elapsed_ms, 4)), element("td", format(fill.quantity, 5)),
      element("td", dollars(fill.price, 4)), element("td", dollars(fill.reference_mid, 4)),
      element("td", dollars(fill.capture, 6), tone(fill.capture)), element("td", format(fill.markout, 3), tone(fill.markout))
    );
    body.append(row);
  }
}

function renderExecutions() {
  const buys = fills.filter(fill => fill.side === "buy").length;
  const sells = fills.filter(fill => fill.side === "sell").length;
  const peak = traceRows.map(row => number(row.inventory)).filter(value => value !== null)
    .reduce((value, inventory) => Math.max(value ?? 0, Math.abs(inventory)), null);
  statCards("execution-stats", run ? [
    ["Buy / sell fills", buys + " / " + sells, "Actual recorded executions"],
    ["Peak absolute inventory", format(peak, 4), "Units · trace samples"],
    ["Capture per unit", fills.length ? dollars(run.spread_capture_per_fill_quantity, 5) : "—", "Before simulated fees"],
    ["Mean adverse markout", basis(run.average_adverse_markout_fraction), format(run.matured_markout_count, 0) + " matured observations"]
  ] : []);
  renderFills();
  chart("inventory-chart", traceRows, [line("inventory", "Inventory", colors.violet, { step: true })], { title: "Inventory over time", zero: true, height: 218 });
  chart("imbalance-chart", traceRows, [
    line("order_book_imbalance", "Book imbalance", colors.blue), line("order_flow_imbalance", "Order-flow imbalance", colors.amber)
  ], { title: "Book and flow imbalance", zero: true, format: v => format(v, 4) });
  chart("adverse-chart", traceRows, [
    metric("average_adverse_markout_fraction", "Mean adverse markout", colors.red),
    metric("toxicity_adjustment_fraction", "Toxicity adjustment", colors.violet)
  ], { title: "Adverse markouts and toxicity", zero: true, format: bpLabel });
  chart("capture-chart", traceRows, [
    line("cumulative_spread_capture", "Cumulative capture", colors.green, { step: true })
  ], { title: "Cumulative spread capture", zero: true, format: dollars });
  chart("drawdown-chart", traceRows, [
    metric("drawdown_fraction", "Peak to current", colors.red)
  ], { title: "Equity drawdown", zero: true, format: bpLabel });
}

function average(values) {
  return values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null;
}

function pairRuns(rows) {
  const key = row => JSON.stringify([row.scenario, row.seed, row.events]);
  const baselines = new Map(rows.filter(row => row.variant === baselineId).map(row => [key(row), row]));
  return rows.flatMap(row => {
    const reference = baselines.get(key(row));
    const net = number(row.net_pnl_after_fees), fixed = number(reference?.net_pnl_after_fees);
    return row.variant === baselineId || net === null || fixed === null ? [] : [{ row, net, fixed, delta: net - fixed }];
  });
}

function renderBenchmark() {
  const phase = byId("phase").value;
  const rows = list(benchmark?.runs).filter(row => row.phase === phase);
  const pairs = pairRuns(rows);
  const complete = pairs.filter(pair => pair.row.variant === completeId);
  const matrix = byId("benchmark-matrix");
  matrix.replaceChildren();
  statCards("benchmark-stats", complete.length ? [
    ["Full strategy mean", dollars(average(complete.map(pair => pair.net))), complete.length + " matched runs"],
    ["Fixed spread mean", dollars(average(complete.map(pair => pair.fixed))), "Same scenarios and seeds"],
    ["Mean paired difference", dollars(average(complete.map(pair => pair.delta))), "Full strategy minus fixed spread", tone(average(complete.map(pair => pair.delta)))],
    ["Full strategy wins", complete.filter(pair => pair.delta > 0).length + " / " + complete.length,
      complete.filter(pair => pair.delta < 0).length + " losses · " + complete.filter(pair => pair.delta === 0).length + " ties"]
  ] : []);

  if (!pairs.length) {
    matrix.append(element("p", benchmarkError || "This report has no matched runs in the selected phase.", "empty"));
    setText("pair-detail", "Generate an evaluation with --benchmark to populate this comparison.");
    return;
  }
  const scenarios = Array.from(new Set(pairs.map(pair => pair.row.scenario)));
  const variants = Array.from(new Set(pairs.map(pair => pair.row.variant)));
  const groups = new Map();
  for (const pair of pairs) {
    const id = pair.row.scenario + "/" + pair.row.variant;
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id).push(pair);
  }
  const table = element("table", undefined, "matrix");
  const head = table.createTHead().insertRow();
  for (const label of ["Scenario", ...variants.map(title)]) {
    const th = element("th", label);
    th.scope = "col";
    head.append(th);
  }
  const body = table.createTBody();
  const scale = Math.max(.01, ...Array.from(groups.values(), values => Math.abs(average(values.map(pair => pair.delta)))));
  if (!groups.has(selectedCell)) selectedCell = scenarios[0] + "/" + (variants.includes(completeId) ? completeId : variants[0]);
  for (const scenario of scenarios) {
    const row = body.insertRow(), heading = element("th", title(scenario));
    heading.scope = "row";
    row.append(heading);
    for (const variant of variants) {
      const cell = row.insertCell(), id = scenario + "/" + variant, group = groups.get(id);
      cell.className = "matrix-cell";
      if (!group) {
        cell.textContent = "—";
        continue;
      }
      const delta = average(group.map(pair => pair.delta));
      const value = (delta > 0 ? "+" : "") + dollars(delta);
      const button = element("button", value, tone(delta));
      button.dataset.pair = id;
      button.style.backgroundColor = delta >= 0
        ? "rgba(54, 158, 122," + (.06 + .29 * Math.abs(delta) / scale) + ")"
        : "rgba(204, 101, 72," + (.07 + .24 * Math.abs(delta) / scale) + ")";
      button.setAttribute("aria-label", title(scenario) + ", " + title(variant) + ": " + value);
      button.setAttribute("aria-pressed", String(id === selectedCell));
      button.addEventListener("click", () => {
        selectedCell = id;
        table.querySelectorAll("button[data-pair]").forEach(item => item.setAttribute("aria-pressed", String(item.dataset.pair === id)));
        showPairs(group);
      });
      cell.append(button);
    }
  }
  matrix.append(table);
  showPairs(groups.get(selectedCell));
}

function showPairs(group) {
  if (!group?.length) return setText("pair-detail", "Select a cell to inspect the matched seeds.");
  const first = group[0].row;
  const label = title(first.scenario) + " · " + title(first.variant) + " · " + first.events + " events/run";
  const values = group.map(({ row, net, fixed, delta }) =>
    "Seed " + row.seed + ": " + dollars(net) + " vs. " + dollars(fixed) + " (Δ " + dollars(delta) + ")"
  );
  setText("pair-detail", [label, ...values].join("  |  "));
}

function renderReport() {
  renderBenchmark();
  chart("cash-chart", traceRows, [
    line("cash", "Cash", colors.blue, { step: true }), line("equity", "Marked equity", colors.violet)
  ], { title: "Cash and marked equity", format: dollars });
  keyValues("run-metrics", [
    ["Net P&L", dollars(run?.net_pnl_after_fees, 6)], ["Gross P&L", dollars(run?.gross_pnl, 6)],
    ["Fees", dollars(run?.fees_paid, 6)], ["Maximum drawdown", basis(run?.maximum_drawdown_fraction)],
    ["Event Sharpe", format(run?.event_sharpe, 4)], ["Fill quantity / attempted quantity", pct(run?.fill_rate_by_quantity)],
    ["Quote uptime", pct(run?.quote_uptime_fraction)],
    ["Pre-trade / venue rejections", format(run?.risk_rejections, 0) + " / " + format(run?.venue_rejections, 0)],
    ["Acknowledgement latency p50 / p95 / p99 (ms)", [run?.p50_ack_latency_ms, run?.p95_ack_latency_ms, run?.p99_ack_latency_ms].map(value => format(value, 4)).join(" / ")],
    ["Open orders at end", format(run?.open_orders_at_end, 0)]
  ]);
  const assumptions = run?.simulation_assumptions;
  keyValues("assumptions", [
    ["Trace source", run?.trace?.source], ["Instrument", run?.trace?.instrument],
    ["Input data", assumptions?.data_source], ["Maker fee", pct(assumptions?.maker_fee_fraction)],
    ["Quote uptime definition", assumptions?.quote_uptime_definition ?? (run?.trace_schema_version === 1 ? "Legacy trace; pending orders can be counted." : "—")],
    ["Sharpe definition", run?.sharpe_assumption], ["Queue model", assumptions?.queue_position_model],
    ["Evaluation policy", benchmark?.parameter_policy], ["Account database (SQLite)", databasePath]
  ]);
}

function renderPage() {
  if (!signedIn) return;
  if (page === "market") renderMarket();
  else if (page === "executions") renderExecutions();
  else renderReport();
}

function startRequest() {
  busy = true;
  byId("replay").disabled = byId("reload").disabled = true;
}

function endRequest() {
  busy = false;
  byId("replay").disabled = !replayOptions;
  byId("reload").disabled = false;
  setText("replay", "Run replay");
}

function handleError(error) {
  if (error.status === 401) showAuth("signin", "Sign in again to continue.");
  else errorAt("run-error", error.message);
}

byId("replay-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (busy || !replayOptions) return;
  const epoch = authEpoch;
  const values = Object.fromEntries(new FormData(event.currentTarget));
  startRequest();
  errorAt("run-error", "");
  setText("replay", "Running…");
  setText("replay-status", "Running simulation and fixed spread baseline.");
  try {
    const report = await api("/api/replay", { ...values, seed: Number(values.seed), events: Number(values.events) });
    if (epoch !== authEpoch) return;
    assignRun(report.run, report.baseline);
    setText("replay-status", "Replay complete.");
  } catch (error) {
    if (epoch === authEpoch) handleError(error);
  } finally {
    if (epoch === authEpoch) endRequest();
  }
});

byId("reload").addEventListener("click", async () => {
  if (busy) return;
  const epoch = authEpoch;
  startRequest();
  try {
    const report = await api("/api/run");
    if (epoch === authEpoch) assignRun(report);
  } catch (error) {
    if (epoch === authEpoch) handleError(error);
  } finally {
    if (epoch === authEpoch) endRequest();
  }
});

for (const id of ["window-start", "window-end"]) {
  byId(id).addEventListener("input", () => {
    const start = byId("window-start"), end = byId("window-end");
    if (Number(start.value) > Number(end.value)) {
      if (id === "window-start") end.value = start.value;
      else start.value = end.value;
    }
    renderMarket();
  });
}
byId("window-reset").addEventListener("click", () => {
  byId("window-start").value = 0;
  byId("window-end").value = byId("window-end").max;
  renderMarket();
});

byId("quote-view").addEventListener("change", renderMarket);
byId("fill-filter").addEventListener("change", renderFills);
byId("phase").addEventListener("change", () => { selectedCell = null; renderBenchmark(); });

byId("download-fills").addEventListener("click", () => {
  const columns = ["execution_id", "side", "elapsed_ms", "quantity", "price", "reference_mid", "capture", "markout"];
  const csvNames = [...columns.slice(0, -2), "capture_usd_per_unit", "signed_markout_bps"];
  const encode = value => {
    if (value == null) return "";
    const raw = String(value);
    const safe = number(raw) === null && /^[\s]*[=+\-@\t\r]/.test(raw) ? "'" + raw : raw;
    return '"' + safe.replaceAll('"', '""') + '"';
  };
  const csv = [csvNames.join(","), ...filteredFills().map(fill => columns.map(key => encode(fill[key])).join(","))].join("\r\n");
  if (fillsUrl) URL.revokeObjectURL(fillsUrl);
  fillsUrl = fileUrl(csv, "text/csv;charset=utf-8");
  const link = element("a");
  link.href = fillsUrl;
  link.download = "quantedge-executions.csv";
  link.click();
});

try {
  const [status, session] = await Promise.all([api("/api/auth/status"), api("/api/auth/session")]);
  databasePath = status.database_path;
  if (session.authenticated) await showWorkspace(session.username);
  else {
    const requested = location.hash.slice(1);
    showAuth(Object.hasOwn(authPages, requested) ? requested : status.setup_required ? "signup" : "signin");
  }
} catch (error) {
  showAuth("signin", error.message);
}
