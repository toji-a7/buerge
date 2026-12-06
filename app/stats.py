"""Visitor counts, kept so that nobody can be told apart in them.

Per UTC day the app counts:

- views of the pages /, /portal, /verifier and /docs (GET, answered with 200)
- where visitors came from: only the host of a Referer from another site, and
  only the first MAX_HOSTS hosts of a day by name; later ones go into "other".
  The public numbers name only the well-known sites in NAMED; everything else
  shows as "other" there. Otherwise anyone could write any domain onto our
  page by sending a made-up Referer (referrer spam).
- requests to those pages from obvious bots, as one number
- new accounts (humans and reporters), seals and reports

It never keeps an IP address, a cookie, a User-Agent or anything else that would
let it recognise a visitor again. That also means it can't count unique
visitors: telling "one person, three views" from "three people" takes an
identifier, and there isn't one.

The counts collect in memory and go to the database once a minute and on
shutdown, added onto what is there. A crash loses at most the last minute. The
demo reset leaves the table alone.
"""
import asyncio
import ipaddress
import logging
import re
import threading
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .config import settings
from .db import SessionLocal, get_db
from .models import DailyCount

log = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/api/v1", tags=["stats"])

PAGES = ("/", "/portal", "/verifier", "/docs")
EVENTS = ("accounts", "seals", "reports")
DAYS = 14
MAX_HOSTS = 50
FLUSH_SECONDS = 60
OTHER = "other"

# Sites the public numbers name. Hosts are stored without "www.".
NAMED = frozenset({
    "news.ycombinator.com", "t.co", "x.com", "twitter.com", "reddit.com", "old.reddit.com",
    "github.com", "bing.com", "duckduckgo.com", "linkedin.com", "bsky.app", "mastodon.social",
    "fosstodon.org", "infosec.exchange", "hachyderm.io",
})
# Google's country sites: google.de, google.co.uk, google.com.au and so on.
GOOGLE = re.compile(r"google\.([a-z]{2,3}|(co|com)\.[a-z]{2})")

# Kinds of rows in daily_count. The name is the page, the host or the event.
VIEW, FROM, BOT, NEW = "view", "from", "bot", "new"

# Crawlers, link previews (chat apps, social networks) and scripts. Matched
# case-insensitively anywhere in the User-Agent. A request without one counts
# as a bot too.
BOT_WORDS = (
    "bot", "crawl", "spider", "slurp", "preview", "fetch", "scan", "monitor", "uptime",
    "headless", "lighthouse", "facebookexternalhit", "embedly", "iframely", "mastodon",
    "http.rb", "curl", "wget", "python", "httpx", "aiohttp", "go-http-client", "java/",
    "okhttp", "axios", "node-fetch", "undici", "libwww", "scrapy", "postman",
)
HOSTNAME = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")

_lock = threading.Lock()
_pending: Counter = Counter()  # (day, kind, name) -> count not yet written
_hosts: dict[date, set[str]] = {}  # hosts that have their own row, per day


def today() -> date:
    return datetime.now(UTC).date()


def is_bot(user_agent: str | None) -> bool:
    ua = (user_agent or "").lower()
    return not ua or any(word in ua for word in BOT_WORDS)


def _bare(host: str) -> str:
    host = host.lower().rstrip(".")
    return host.removeprefix("www.")


def referrer_host(referer: str | None, own_hosts: set[str]) -> str | None:
    """The host a visitor came from, "other" if it isn't a plain domain name, or
    None if there was no Referer or it was one of our own pages."""
    if not referer:
        return None
    try:
        parts = urlsplit(referer.strip())
        host = parts.hostname
    except ValueError:
        return OTHER
    if parts.scheme not in ("http", "https") or not host:
        return OTHER
    host = _bare(host)
    if host in own_hosts:
        return None
    # Addresses and names without a dot (localhost, intranet hosts) say more
    # about one visitor's machine than about where the demo was linked.
    try:
        ipaddress.ip_address(host)
        return OTHER
    except ValueError:
        pass
    if len(host) > 100 or not HOSTNAME.fullmatch(host):
        return OTHER
    return host


def shown(host: str) -> str:
    """How a stored host appears in public: by name if it is well known, else "other"."""
    return host if host in NAMED or GOOGLE.fullmatch(host) else OTHER


def _own_hosts(request: Request) -> set[str]:
    own = {_bare(urlsplit(settings.public_url).hostname or "")}
    host = request.headers.get("host", "").rsplit(":", 1)[0]
    if host:
        own.add(_bare(host))
    return own


def page_view(request: Request) -> None:
    """Count one view of a page. Called by the page routes once the page is ready."""
    if request.method != "GET" or request.url.path not in PAGES:
        return
    day = today()
    if is_bot(request.headers.get("user-agent")):
        with _lock:
            _pending[(day, BOT, "")] += 1
        return
    source = referrer_host(request.headers.get("referer"), _own_hosts(request))
    with _lock:
        _pending[(day, VIEW, request.url.path)] += 1
        if source is None:
            return
        known = _hosts.setdefault(day, set())
        if source != OTHER and source not in known:
            if len(known) >= MAX_HOSTS:
                source = OTHER
            else:
                known.add(source)
        _pending[(day, FROM, source)] += 1


def event(name: str) -> None:
    """Count a new account, seal or report."""
    with _lock:
        _pending[(today(), NEW, name)] += 1


def flush() -> int:
    """Add what was counted since the last flush to the database. Returns the rows written."""
    with _lock:
        batch = dict(_pending)
        _pending.clear()
        # Yesterday's hosts can still come in from a request that started
        # before midnight; anything older is done.
        for day in [d for d in _hosts if d < today() - timedelta(days=1)]:
            del _hosts[day]
    if not batch:
        return 0
    rows = [{"day": d, "kind": k, "name": n, "count": c} for (d, k, n), c in batch.items()]
    stmt = insert(DailyCount).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["day", "kind", "name"],
        set_={"count": DailyCount.count + stmt.excluded["count"]},
    )
    try:
        with SessionLocal() as db:
            db.execute(stmt)
            db.commit()
    except Exception:
        # Keep the counts for the next try rather than losing them.
        with _lock:
            _pending.update(batch)
        raise
    return len(rows)


def load() -> None:
    """After a start: which hosts today already has, so the limit holds across restarts."""
    with SessionLocal() as db:
        names = db.scalars(
            select(DailyCount.name).where(
                DailyCount.day == today(), DailyCount.kind == FROM, DailyCount.name != OTHER
            )
        ).all()
    with _lock:
        _hosts[today()] = set(names)


def clear() -> None:
    """Forget what is in memory (tests)."""
    with _lock:
        _pending.clear()
        _hosts.clear()


async def flush_every_minute() -> None:
    while True:
        await asyncio.sleep(FLUSH_SECONDS)
        try:
            await run_in_threadpool(flush)
        except Exception:
            log.exception("Writing the visitor counts failed, trying again in a minute")


def summary(db: Session, days: int = DAYS) -> dict:
    last = today()
    first = last - timedelta(days=days - 1)
    counts: Counter = Counter()
    for d, kind, name, n in db.execute(
        select(DailyCount.day, DailyCount.kind, DailyCount.name, DailyCount.count).where(
            DailyCount.day >= first
        )
    ):
        counts[(d, kind, name)] += n
    # Then what hasn't been written yet. In this order a flush in between can
    # make the numbers lag for a moment, but never count anything twice.
    with _lock:
        for (d, kind, name), n in _pending.items():
            if d >= first:
                counts[(d, kind, name)] += n

    out_days = []
    hosts: Counter = Counter()
    for i in range(days):
        d = last - timedelta(days=i)
        sources: Counter = Counter()
        for (day, kind, name), n in counts.items():
            if day == d and kind == FROM:
                sources[shown(name)] += n
        hosts.update(sources)
        out_days.append({
            "date": d.isoformat(),
            "views": {p: counts[(d, VIEW, p)] for p in PAGES},
            "bots": counts[(d, BOT, "")],
            **{e: counts[(d, NEW, e)] for e in EVENTS},
            "referrers": dict(sorted(sources.items(), key=lambda kv: (-kv[1], kv[0]))),
        })
    return {
        "from": first.isoformat(),
        "to": last.isoformat(),
        "days": out_days,
        "referrers": [
            {"host": h, "views": n}
            for h, n in sorted(hosts.items(), key=lambda kv: (kv[0] == OTHER, -kv[1], kv[0]))
        ],
    }


@router.get("/stats")
def get_stats(db: Session = Depends(get_db)):
    """Daily counts for the last 14 days (UTC): page views, where visitors came
    from (host only), bot requests, new accounts, seals and reports.

    There is no number of unique visitors. Nothing is stored that could tell
    two visits apart.
    """
    return summary(db)
