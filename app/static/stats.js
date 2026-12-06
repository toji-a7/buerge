// The stats page. No chart library: the bars are spans whose width is set
// through the DOM, which the Content Security Policy allows.

const PAGES = ["/", "/portal", "/verifier", "/docs"];

const day = iso => new Date(iso + "T00:00:00Z").toLocaleDateString("en-GB", {
  weekday: "short", day: "numeric", month: "short", timeZone: "UTC",
});
const total = obj => Object.values(obj).reduce((a, b) => a + b, 0);
const n = value => ({ content: value.toLocaleString("en-US"), cls: "n num" });

function bar(value, max) {
  const track = el("span", null, "bar");
  const fill = el("span");
  fill.style.width = max ? `${(value / max) * 100}%` : "0";
  track.append(fill);
  return track;
}

function showError(msg) { $("error").textContent = msg || ""; }

async function load() {
  const s = await api("/stats");
  showError("");
  const days = s.days;
  const views = days.map(d => total(d.views));
  const most = Math.max(0, ...views);
  const sum = key => days.reduce((a, d) => a + d[key], 0);

  $("sumViews").textContent = total(views).toLocaleString("en-US");
  $("sumAccounts").textContent = sum("accounts").toLocaleString("en-US");
  $("sumSeals").textContent = sum("seals").toLocaleString("en-US");
  $("sumReports").textContent = sum("reports").toLocaleString("en-US");

  draw("views", days, (d, i) => row([
    { content: day(d.date), cls: "nowrap" },
    ...PAGES.map(p => n(d.views[p])),
    n(views[i]),
    { content: bar(views[i], most), cls: "bar-cell" },
    { content: d.bots.toLocaleString("en-US"), cls: "n num muted" },
  ]));

  const top = Math.max(0, ...s.referrers.map(r => r.views));
  draw("referrers", s.referrers, r => row([
    r.host === "other" ? { content: "other", cls: "muted" } : mono(r.host),
    n(r.views),
    { content: bar(r.views, top), cls: "bar-cell" },
  ]), "No visits from other sites yet.");

  draw("activity", days, d => row([
    { content: day(d.date), cls: "nowrap" },
    n(d.accounts), n(d.seals), n(d.reports),
  ]));
}

loadConfig().catch(() => {});
load().catch(e => showError(e.message));
poll(() => load().catch(e => showError(e.message)), 60000);
