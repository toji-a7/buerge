let reporter = stored("buerge_reporter");
let current = null;     // the last check result, for "Report abuse"
let shownKey = null;    // so polling only redraws the result when it changed
let startBalance = "–"; // what a new reporter account starts with

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const ISO = /^\d{4}-\d\d-\d\dT/;

// state -> look of the status line
const STATES = {
  valid: ["is-ok", "check", "Valid"],
  frozen: ["is-warn", "clock", "Valid, pledge frozen"],
  unbacked: ["is-warn", "alert", "Valid, no pledge left"],
  blocked: ["is-bad", "ban", "Blocked"],
  expired: ["is-bad", "clock", "Expired"],
  unknown: ["is-bad", "x", "Unknown seal"],
  invalid: ["is-bad", "x", "Invalid seal"],
};

function checkItem(c) {
  let kind = c.ok === true ? "ok" : c.ok === false ? "bad" : "none";
  let iconName = c.ok === true ? "check" : c.ok === false ? "x" : "minus";
  const detail = el("span", null, "detail");
  if (c.id === "status" && c.detail === "pledge frozen") {
    kind = "warn"; iconName = "clock";
    detail.classList.add("warn");
    append(detail, "pledge frozen", c.deadline ? [" · ", countdown(c.deadline), " to object"] : "");
  } else if (c.id === "status" && c.detail === "no pledge left") {
    kind = "warn"; iconName = "alert";
    detail.classList.add("warn");
    detail.textContent = c.detail;
  } else if (c.id === "expiry" && typeof c.detail === "string" && ISO.test(c.detail)) {
    detail.textContent = (c.ok === false ? "expired " : "until ") + dateTime(c.detail);
  } else if (c.id === "binding" && c.ok === true && c.detail) {
    detail.textContent = "key " + short(c.detail, 8, 4);
    detail.title = c.detail;
  } else {
    detail.textContent = c.detail ?? (c.ok === true ? "ok" : c.ok === false ? "failed" : "not checked");
  }
  if (c.ok === false) detail.classList.add("bad");
  const li = el("li");
  li.append(icon(iconName, "c-" + kind), el("span", c.label), detail);
  return li;
}

function fact(label, value, title) {
  const div = el("div");
  const dd = append(el("dd"), value);
  if (title) dd.title = title;
  div.append(el("dt", label), dd);
  return div;
}

function showResult(d, token) {
  current = d;
  const [cls, iconName, title] = STATES[d.state] || (d.valid ? STATES.valid : STATES.invalid);
  const box = el("div", null, "result " + cls);

  const head = el("div", null, "result-head");
  const badge = el("span", null, "badge");
  badge.append(icon(iconName));
  const text = el("div");
  text.append(el("div", title, "result-title"), el("div", d.reason || "", "result-reason"));
  head.append(badge, text);
  box.append(head);

  if (d.checks && d.checks.length) {
    const ul = el("ul", null, "checks");
    ul.setAttribute("aria-label", "Checks");
    ul.append(...d.checks.map(checkItem));
    box.append(ul);
  }

  if (d.seal_id) {
    const facts = el("dl", null, "facts");
    if (d.agent) facts.append(fact("Agent", d.agent));
    facts.append(fact("Seal", short(d.seal_id, 8, 4), d.seal_id));
    if (d.pledge_amount !== undefined) {
      facts.append(fact("Pledge", money(d.pledge_amount) + (d.pledge_status === "frozen" ? " (frozen)" : "")));
    }
    box.append(facts);
  }

  const counting = (d.checks || []).some(c => c.id === "status" && c.deadline);
  if (d.report && !(d.report.status === "open" && counting)) {
    const note = el("p", null, "result-note warn");
    if (d.report.status === "open") {
      append(note, "A report against this seal is running. ", countdown(d.report.deadline),
        " left for the human to object.");
    } else {
      note.textContent = "A report against this seal is disputed and waiting for arbitration.";
    }
    box.append(note);
  }

  if (token && token.split(".").length >= 3 && b64urlJson(token.split(".")[0])) box.append(sealView(token));
  $("result").replaceChildren(box);
  $("report").disabled = !d.seal_id;
}

function showError(msg) {
  current = null;
  shownKey = null;
  const box = el("div", null, "result is-bad");
  const head = el("div", null, "result-head");
  const badge = el("span", null, "badge");
  badge.append(icon("x"));
  const text = el("div");
  text.append(el("div", "Could not check", "result-title"), el("div", msg, "result-reason"));
  head.append(badge, text);
  box.append(head);
  $("result").replaceChildren(box);
}

async function check(quiet = false) {
  const t = $("token").value.trim();
  if (!t) return;
  try {
    const byId = UUID.test(t);
    const d = byId
      ? await api(`/seals/${t.toLowerCase()}`)
      : await api("/verify", { method: "POST", body: JSON.stringify({ token: t }) });
    const key = t + JSON.stringify(d);
    if (quiet && key === shownKey) return;
    shownKey = key;
    showResult(d, byId ? null : t);
  } catch (e) {
    if (quiet) return;
    showError(e.status === 404 ? "No seal with this ID." : e.message);
  }
}

function showReporter(r) {
  $("reporterName").replaceChildren(r.name + " ", mono(short(r.id, 8, 0)));
  $("balance").textContent = money(r.balance);
}

async function ensureReporter() {
  if (reporter) {
    try {
      showReporter(await api(`/reporters/${reporter.id}`, { key: reporter.key }));
      return reporter;
    } catch (e) {
      // Gone after a demo reset, or a stale key: start a new reporter.
      if (![401, 403, 404].includes(e.status)) throw e;
    }
  }
  const r = await api("/reporters", { method: "POST", body: JSON.stringify({ name: "Website" }) });
  reporter = { id: r.id, key: r.key, name: r.name };
  localStorage.setItem("buerge_reporter", JSON.stringify(reporter));
  showReporter(r);
  return reporter;
}

async function refreshReporter() {
  if (!reporter) return;
  try {
    showReporter(await api(`/reporters/${reporter.id}`, { key: reporter.key }));
  } catch (e) {
    if ([401, 403, 404].includes(e.status)) {
      localStorage.removeItem("buerge_reporter");
      reporter = null;
      $("reporterName").textContent = "a new website account";
      $("balance").textContent = startBalance;
    }
  }
}

async function report() {
  $("reportMsg").textContent = "";
  if (!current || !current.seal_id) {
    $("reportMsg").textContent = "Check a seal first, then report it.";
    return;
  }
  try {
    await ensureReporter();
    const r = await api("/reports", {
      method: "POST", key: reporter.key,
      body: JSON.stringify({ seal_id: current.seal_id, reason: $("reason").value }),
    });
    $("reportMsg").textContent = `Filed. The pledge is frozen until ${time(r.deadline)} unless the human objects.`;
    $("reason").value = "";
    await Promise.all([check(), refreshReporter(), loadReports(), loadAudit()]);
  } catch (e) {
    $("reportMsg").textContent = "Error: " + e.message;
  }
}

async function resolve(id, outcome) {
  try {
    await api(`/reports/${id}/resolve`, { method: "POST", body: JSON.stringify({ outcome }) });
  } catch (e) { $("reportMsg").textContent = "Error: " + e.message; }
  await Promise.all([loadReports(), refreshReporter(), loadAudit(), check(true)]);
}

function reportStatus(r) {
  if (r.status === "open") return tag(["open, ", countdown(r.deadline), " to object"], "warn");
  if (r.status === "disputed") return tag("disputed", "warn");
  if (r.status === "upheld") return tag(`upheld (${r.resolution}), paid ${money(r.payout)}`, "bad");
  return tag(`rejected (${r.resolution}), bond of ${money(r.bond)} lost`, "neutral");
}

async function loadReports() {
  const list = await api("/reports");
  draw("reports", list, r => row([
    { content: time(r.created_at), cls: "mono" },
    { content: r.agent, cls: "nowrap" },
    r.reporter_name,
    [reportStatus(r), r.reason ? el("span", r.reason, "sub") : ""],
    {
      content: r.status === "disputed"
        ? [button("Uphold", () => resolve(r.id, "upheld")), button("Reject", () => resolve(r.id, "rejected"))]
        : "",
      cls: "actions",
    },
  ]), "No reports yet.");
}

async function loadActions() {
  const list = await api("/agent/actions");
  draw("actions", list, a => row([
    { content: time(a.time), cls: "mono" },
    { content: a.agent || "–", cls: "nowrap" },
    a.action,
    [tag(a.accepted ? "accepted" : "refused", a.accepted ? "ok" : "bad"), el("span", a.reason, "sub")],
    a.seal_id ? (a.bound ? tag("bound", "ok") : tag("bearer", "neutral")) : "–",
    {
      content: a.seal_id ? button("Load", () => { $("token").value = a.seal_id; check(); }) : "",
      cls: "actions",
    },
  ]), "No agent actions yet. Try the agent simulator.");
}

async function loadAudit() {
  const d = await api("/audit?limit=15");
  const c = d.chain;
  const line = $("chain");
  if (c.valid) {
    line.className = "chain ok";
    line.replaceChildren(icon("check"), "Chain intact",
      el("span", ` · ${c.entries} entries · head ${short(c.head)}`, "rest"));
    line.title = c.head || "";
  } else {
    line.className = "chain bad";
    line.replaceChildren(icon("x"), `Chain broken at entry ${c.broken_at}`,
      el("span", ` · ${c.entries} entries verified before it`, "rest"));
    line.title = "";
  }
  draw("audit", d.entries, e => row([
    { content: e.id, cls: "mono" },
    { content: time(e.at), cls: "mono" },
    e.event,
    { content: (() => { const s = mono(short(e.hash)); s.title = e.hash; return s; })(), cls: "mono" },
  ]), "The log is empty.");
}

$("check").addEventListener("click", () => check());
$("token").addEventListener("keydown", e => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) check();
});
$("report").addEventListener("click", report);
$("example").addEventListener("click", async () => {
  try { $("token").value = (await api("/demo/example-seal")).token; check(); }
  catch (e) { showError(e.message); }
});

loadConfig().then(c => {
  startBalance = money(c.reporter_start_balance);
  if (!reporter) $("balance").textContent = startBalance;
  $("bond").textContent = money(c.report_bond);
  $("window").textContent = c.challenge_minutes;
  $("example").hidden = !c.demo;
}).catch(e => showError(e.message));
refreshReporter();

// The portal links here with the token in the fragment, which never reaches
// the server or its logs. ?token= still works for older links.
const fromLink = new URLSearchParams(location.hash.slice(1)).get("token")
  || new URLSearchParams(location.search).get("token");
if (fromLink) { $("token").value = fromLink; check(); }

const refresh = () => Promise.all([
  loadReports(), loadActions(), loadAudit(),
  // A running report changes the seal's state when its deadline passes.
  current && (current.report || current.state === "frozen") ? check(true) : null,
]).catch(() => {});
refresh();
poll(refresh);
