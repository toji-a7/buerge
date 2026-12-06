let account = stored("buerge_account");

function fail(e) { $("error").textContent = "Error: " + e.message; }
function clearError() { $("error").textContent = ""; }

const SEAL_STATUS = { valid: "ok", blocked: "bad" };

function reportStatus(r) {
  if (r.status === "open") {
    return tag(["open, ", countdown(r.deadline), " left to object"], "warn");
  }
  if (r.status === "disputed") return tag("disputed, waiting for arbitration", "warn");
  if (r.status === "upheld") return tag(`upheld (${r.resolution}), ${money(r.pledge_forfeited)} forfeited`, "bad");
  return tag("rejected, your pledge is free again", "neutral");
}

function showStart() {
  $("start").hidden = false;
  $("account").hidden = true;
}

function show(h) {
  $("start").hidden = true;
  $("account").hidden = false;
  $("accountId").textContent = h.id;
  $("accountId").title = h.id;
  $("status").replaceChildren(tag(h.status, h.status === "ok" ? "ok" : "bad"));
  $("pledge").textContent = money(h.pledge_amount);
  const frozen = h.pledge_status === "frozen";
  $("pledgeStatus").replaceChildren(frozen ? tag("frozen", "warn") : "");
  $("deposit").disabled = frozen;
  $("issue").disabled = frozen || !(h.pledge_amount > 0);
  $("issue").title = frozen ? "Your pledge is frozen by a running report"
    : h.pledge_amount > 0 ? "" : "Deposit a pledge first";
  draw("seals", h.seals, s => row([
    { content: s.agent, cls: "nowrap" },
    { content: mono(short(s.id, 8, 4)), cls: "mono" },
    { content: dateTime(s.valid_until), cls: "mono" },
    s.bound ? tag("bound", "ok") : tag("bearer", "neutral"),
    tag(s.status, SEAL_STATUS[s.status] || "neutral"),
    { content: [
      copyButton(() => s.id, "ID"),
      (() => {
        const a = el("a", "Check", "btn btn-sm");
        a.href = "/verifier#token=" + encodeURIComponent(s.id);
        return a;
      })(),
    ], cls: "actions" },
  ]), "No seals yet.");
  draw("reports", h.reports, r => row([
    r.agent,
    r.reason || "–",
    reportStatus(r),
    { content: r.status === "open" ? button("Object", () => object(r.id)) : "", cls: "actions" },
  ]), "No reports against your seals.");
}

async function load() {
  if (!account) { showStart(); return; }
  try {
    show(await api(`/humans/${account.id}`, { key: account.key }));
  } catch (e) {
    if ([401, 403, 404].includes(e.status)) {
      // Wiped by the daily demo reset, or a key that no longer matches.
      localStorage.removeItem("buerge_account");
      account = null;
      showStart();
    } else {
      fail(e);
    }
  }
}

async function createAccount() {
  clearError();
  try {
    const h = await api("/humans", { method: "POST" });
    account = { id: h.id, key: h.key };
    localStorage.setItem("buerge_account", JSON.stringify(account));
    show(h);
  } catch (e) { fail(e); }
}

async function depositPledge() {
  clearError();
  try {
    show(await api(`/humans/${account.id}/pledge`, {
      method: "POST", key: account.key, body: JSON.stringify({ amount: Number($("amount").value) }),
    }));
  } catch (e) { fail(e); }
}

async function issueSeal() {
  clearError();
  const body = { agent: $("agent").value, days: Number($("days").value) };
  const agentKey = $("agentKey").value.trim();
  if (agentKey) body.agent_key = agentKey;
  try {
    const s = await api(`/humans/${account.id}/seals`, {
      method: "POST", key: account.key, body: JSON.stringify(body),
    });
    $("new").hidden = false;
    $("newInfo").textContent = `New seal for ${s.agent}, valid until ${dateTime(s.valid_until)}, `
      + (s.bound ? "bound to the agent's key." : "not bound to a key (bearer seal).")
      + " It is only shown once, so copy it now.";
    $("newSeal").replaceChildren(sealView(s.token));
    $("verifyLink").href = "/verifier#token=" + encodeURIComponent(s.token);
    await load();
  } catch (e) { fail(e); }
}

async function object(reportId) {
  clearError();
  try {
    await api(`/reports/${reportId}/dispute`, { method: "POST", key: account.key });
    await load();
  } catch (e) { fail(e); }
}

$("create").addEventListener("click", createAccount);
$("deposit").addEventListener("click", depositPledge);
$("issue").addEventListener("click", issueSeal);
$("forget").addEventListener("click", () => {
  localStorage.removeItem("buerge_account");
  account = null;
  $("new").hidden = true;
  $("newSeal").replaceChildren();
  load();
});

loadConfig().then(c => {
  $("days").max = c.max_seal_days;
  $("days").value = Math.min(30, c.max_seal_days);
  $("amount").max = c.max_deposit;
}).catch(fail);
load();
poll(() => { if (account) load(); });
