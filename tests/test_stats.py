"""The visitor counts: what is counted, what isn't, and that the demo reset keeps them."""
import pytest
from sqlalchemy import select

from app import demo, stats
from app.db import SessionLocal
from app.models import DailyCount

from helpers import API

BROWSER = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def visit(client, path="/", referer=None, ua=BROWSER):
    headers = {"User-Agent": ua}
    if referer:
        headers["Referer"] = referer
    return client.get(path, headers=headers)


def today(client):
    r = client.get(f"{API}/stats")
    assert r.status_code == 200
    return r.json()["days"][0]


def stored():
    with SessionLocal() as db:
        return {(k, n): c for k, n, c in db.execute(
            select(DailyCount.kind, DailyCount.name, DailyCount.count))}


def test_page_views_are_counted(client):
    for path in ["/", "/", "/portal", "/verifier", "/docs"]:
        assert visit(client, path).status_code == 200
    # Not pages, or not answered with 200: none of these count.
    visit(client, "/stats")
    visit(client, "/static/style.css")
    visit(client, f"{API}/config")
    assert visit(client, "/nowhere").status_code == 404
    client.post("/")

    day = today(client)
    assert day["views"] == {"/": 2, "/portal": 1, "/verifier": 1, "/docs": 1}
    assert day["bots"] == 0 and day["referrers"] == {}

    # The same numbers once they are in the database, not twice.
    assert stats.flush() == 4
    assert today(client)["views"] == {"/": 2, "/portal": 1, "/verifier": 1, "/docs": 1}
    visit(client, "/")
    stats.flush()
    assert stored()[("view", "/")] == 3


@pytest.mark.parametrize("ua", [
    "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
    "Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)",
    "facebookexternalhit/1.1",
    "http.rb/5.1.1 (Mastodon/4.2.0; +https://mastodon.social/)",
    "curl/8.5.0",
    "python-requests/2.32.3",
    "",
])
def test_bots_are_counted_apart(client, ua):
    visit(client, "/", referer="https://t.co/abc", ua=ua)
    day = today(client)
    assert day["bots"] == 1
    assert day["views"]["/"] == 0 and day["referrers"] == {}


def test_browsers_are_not_bots():
    for ua in [BROWSER,
               "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
               "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1",
               "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"]:
        assert not stats.is_bot(ua)


@pytest.mark.parametrize("referer, host", [
    ("https://t.co/AbC123", "t.co"),
    ("https://news.ycombinator.com/item?id=4242", "news.ycombinator.com"),
    ("https://mastodon.social/@someone/1131", "mastodon.social"),
    ("https://www.Example.com:8443/a/b?q=secret#frag", "example.com"),
    ("https://user:pass@forum.example.org/thread", "forum.example.org"),
    ("http://testserver/portal", None),          # our own pages
    ("https://www.buerge.app/verifier", None),
    ("http://192.168.1.5:3000/notes", "other"),  # an address says too much
    ("http://[2001:db8::1]/", "other"),
    ("http://localhost:8000/", "other"),
    ("android-app://com.google.android.gm/", "other"),
    ("no url at all", "other"),
    ("", None),
    (None, None),
])
def test_referrer_is_cut_to_the_host(referer, host):
    assert stats.referrer_host(referer, {"testserver", "buerge.app"}) == host


def test_only_the_host_is_kept(client):
    visit(client, "/", referer="https://news.ycombinator.com/item?id=4242")
    visit(client, "/portal", referer="https://www.reddit.com/r/something/comments/xyz/")
    visit(client, "/verifier", referer="http://testserver/")
    r = client.get(f"{API}/stats")
    assert r.json()["days"][0]["referrers"] == {"news.ycombinator.com": 1, "reddit.com": 1}
    assert r.json()["referrers"] == [{"host": "news.ycombinator.com", "views": 1},
                                     {"host": "reddit.com", "views": 1}]
    assert "4242" not in r.text and "comments" not in r.text
    stats.flush()
    assert {n for k, n in stored() if k == "from"} == {"news.ycombinator.com", "reddit.com"}


@pytest.mark.parametrize("host, public", [
    ("t.co", "t.co"),
    ("old.reddit.com", "old.reddit.com"),
    ("google.com", "google.com"),
    ("google.de", "google.de"),
    ("google.co.uk", "google.co.uk"),
    ("google.com.au", "google.com.au"),
    ("google.evil.example", "other"),
    ("google.com.evil.example", "other"),
    ("notgoogle.com", "other"),
    ("news.ycombinator.com.evil.example", "other"),
    ("buy-cheap-pills.example", "other"),
])
def test_only_well_known_sites_are_named(host, public):
    assert stats.shown(host) == public


def test_unknown_sites_are_other_in_public(client):
    for referer in ["https://t.co/a", "https://www.google.de/", "https://spam-shop.example/x",
                    "https://google.evil.example/", "https://spam-shop.example/y"]:
        visit(client, "/", referer=referer)
    r = client.get(f"{API}/stats")
    assert r.json()["days"][0]["referrers"] == {"other": 3, "google.de": 1, "t.co": 1}
    assert r.json()["referrers"] == [{"host": "google.de", "views": 1},
                                     {"host": "t.co", "views": 1},
                                     {"host": "other", "views": 3}]
    assert "spam-shop" not in r.text and "evil" not in r.text
    # The database keeps the hosts.
    stats.flush()
    assert stored()[("from", "spam-shop.example")] == 2
    assert stored()[("from", "google.evil.example")] == 1


def test_hosts_per_day_are_capped(client, monkeypatch):
    monkeypatch.setattr(stats, "MAX_HOSTS", 3)
    for host in ["a.example", "b.example", "c.example", "d.example", "e.example", "a.example"]:
        visit(client, "/", referer=f"https://{host}/")
    stats.flush()
    hosts = {n: c for (k, n), c in stored().items() if k == "from"}
    assert hosts == {"a.example": 2, "b.example": 1, "c.example": 1, "other": 2}
    # Still after a restart: the hosts already in the database count against the limit.
    stats.clear()
    stats.load()
    visit(client, "/", referer="https://f.example/")
    visit(client, "/", referer="https://b.example/")
    stats.flush()
    hosts = {n: c for (k, n), c in stored().items() if k == "from"}
    assert hosts == {"a.example": 2, "b.example": 2, "c.example": 1, "other": 3}


def test_nothing_about_the_visitor_is_stored(client):
    visit(client, "/", referer="https://t.co/x", ua="Mozilla/5.0 SecretBrowser/9.9")
    client.get("/portal", headers={"X-Forwarded-For": "203.0.113.7"})
    stats.flush()
    rows = stored()
    assert set(rows) == {("view", "/"), ("view", "/portal"), ("from", "t.co")}
    assert {c.name for c in DailyCount.__table__.columns} == {"day", "kind", "name", "count"}


def test_accounts_seals_and_reports_are_counted(flow):
    human = flow.human()
    flow.human(pledge=0)
    seal = flow.seal(human)
    assert flow.issue(flow.human(pledge=0)).status_code == 409  # no pledge: no seal, not counted
    assert flow.report(seal, flow.reporter()).status_code == 201
    day = today(flow.c)
    assert (day["accounts"], day["seals"], day["reports"]) == (4, 1, 1)


def test_reset_keeps_the_counts(flow, demo_mode):
    flow.seal(flow.human())
    visit(flow.c, "/", referer="https://t.co/x")
    stats.flush()
    visit(flow.c, "/portal")  # still in memory when the reset runs
    demo.reset()
    day = today(flow.c)
    assert day["views"] == {"/": 1, "/portal": 1, "/verifier": 0, "/docs": 0}
    assert day["referrers"] == {"t.co": 1}
    # The reset's own example human and seal aren't visitors' doing.
    assert (day["accounts"], day["seals"]) == (1, 1)
    assert stored()[("new", "accounts")] == 1


def test_counts_survive_a_failed_write(client, monkeypatch):
    visit(client, "/")

    def broken():
        raise RuntimeError("database gone")

    monkeypatch.setattr(stats, "SessionLocal", broken)
    with pytest.raises(RuntimeError):
        stats.flush()
    monkeypatch.undo()
    assert stats.flush() == 1
    assert stored() == {("view", "/"): 1}


def test_fourteen_days_newest_first(client):
    body = client.get(f"{API}/stats").json()
    assert len(body["days"]) == 14
    assert body["days"][0]["date"] == body["to"] and body["days"][-1]["date"] == body["from"]
    assert set(body["days"][0]) == {"date", "views", "bots", "accounts", "seals", "reports",
                                    "referrers"}


def test_footer_links_to_stats(client):
    for path in ["/", "/portal", "/verifier", "/stats"]:
        assert '<a href="/stats">Stats</a>' in client.get(path).text
