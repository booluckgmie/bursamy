"""Collector for Bursa Malaysia's investor-relations newsroom (https://bursa.listedcompany.com/newsroom.html).

The site is server-rendered HTML, robots.txt allows generic crawlers. One year of announcements is a single page
(/newsroom.html/year/YYYY) and /newsroom.html/cat/<id>/year/YYYY gives the category of each item. Detail pages
(/news.html/id/N) carry the full text. The collector diffs against data/ and keeps:

  * every superseded body in the record's `versions` (an edit is never overwritten),
  * a `notice.removed` event, with the HTTP status of the detail page, when an item leaves the listing,
  * a hash of the body and of body + attachments, so tampering with stored data is detectable.

Usage:  python -m scraper.collect                 # current year (+ last year in Jan/Feb)
        python -m scraper.collect --full          # every year back to 2004
        python -m scraper.collect --years 2025    # chosen years
        python -m scraper.collect --recheck-days 45
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE = "https://bursa.listedcompany.com"
ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("BURSA_DATA_DIR", ROOT / "data"))
UA = os.environ.get("BURSA_USER_AGENT", "bursa-notices-collector/1.0 (+https://github.com/booluckgmie/bursamy)")
FIRST_YEAR = 2004
# most specific first: an item listed under several filters takes the first match
CATS = {10820: "financial-result", 10821: "annual-report", 10822: "entitlement", 10819: "corporate-info",
        167: "shareholding", 166: "listing-circular", 169: "circular", 165: "announcement"}
MAX_REMOVED_SHARE = 0.2     # more than this share of a year vanishing at once = a broken listing, not retractions
MAX_VERSIONS = 20
log = logging.getLogger("bursa")


# --------------------------------------------------------------------------- http
class Blocked(RuntimeError):
    """Bursa's bot protection (AWS WAF) answered with a challenge instead of the page.
    Not retried and not worked around: the run stops and says so."""


def is_waf_challenge(r) -> bool:
    action = (r.headers.get("x-amzn-waf-action") or "").lower()
    return action in ("challenge", "captcha")


class Client:
    def __init__(self, delay: float = 0.6, timeout: int = 40):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA})
        self.delay, self.timeout, self._last = delay, timeout, 0.0

    def get(self, path: str) -> requests.Response:
        url = path if path.startswith("http") else BASE + path
        for attempt in range(4):
            wait = self.delay - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            try:
                r = self.s.get(url, timeout=self.timeout)
            except requests.RequestException:
                r = None
            self._last = time.monotonic()
            if r is not None and is_waf_challenge(r):
                raise Blocked(f"blocked by Bursa's bot protection (HTTP {r.status_code}, WAF {r.headers.get('x-amzn-waf-action')}): {url}")
            if r is not None and r.status_code < 500 and r.status_code != 429:
                return r
            time.sleep(2 ** attempt * 3)
        raise RuntimeError(f"GET failed after retries: {url}")


# --------------------------------------------------------------------------- parsing
def clean(s: str) -> str:
    return re.sub(r"[ \t\r\f\v]+", " ", s or "").strip()


def sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def parse_listing(html: str) -> list[dict]:
    """Rows of a list page: date | title (a link to /news.html/id/N)."""
    soup = BeautifulSoup(html, "lxml")
    items, seen = [], set()
    for row in soup.select("tr"):
        d, a = row.select_one(".ir_newsDate_all"), row.select_one(".ir_newsTitle_all a[href]")
        if not d or not a:
            continue
        m = re.search(r"/news\.html/id/(\d+)", a["href"])
        if not m or m.group(1) in seen:
            continue
        try:
            pub = datetime.strptime(clean(d.get_text()), "%d %b %Y").date()
        except ValueError:
            continue
        seen.add(m.group(1))
        items.append({"id": m.group(1), "title": clean(a.get_text()), "published_date": pub.isoformat(),
                      "year": pub.year, "url": f"{BASE}/news.html/id/{m.group(1)}"})
    return items


def skip_offsets(html: str) -> list[int]:
    return sorted({int(n) for n in re.findall(r"/skip/(\d+)", html)})


def parse_detail(html: str) -> dict | None:
    """Title, plain-text body and attachment links of /news.html/id/N. None when it is not an article."""
    soup = BeautifulSoup(html, "lxml")
    body = soup.select_one("div.news_body")
    if not body:
        return None
    h2 = body.find_previous("h2")
    for t in body.find_all(["script", "style"]):
        t.decompose()
    atts, seen = [], set()
    for a in body.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("#", "javascript:", "mailto:")):
            continue
        url = urljoin(BASE + "/", href)
        if url in seen:
            continue
        seen.add(url)
        atts.append({"url": url, "label": clean(a.get_text()) or url.rsplit("/", 1)[-1],
                     "ext": url.split("?")[0].rsplit(".", 1)[-1].lower() if re.search(r"\.\w{2,4}(\?|$)", url) else ""})
    text = body.get_text("\n")
    text = "\n".join(l for l in (clean(x) for x in text.splitlines()) if l)
    return {"title": clean(h2.get_text()) if h2 else "", "body_text": text, "attachments": atts}


def hashes(parsed: dict) -> tuple[str, str]:
    bh = sha(parsed["body_text"])
    return bh, sha(bh + "|" + "|".join(sorted(a["url"] for a in parsed["attachments"])))


# --------------------------------------------------------------------------- storage
def read_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    if not p.exists() or p.read_text(encoding="utf-8") != text:
        p.write_text(text, encoding="utf-8")


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def is_historical(published: str) -> bool:
    return date.fromisoformat(published) < date.today() - timedelta(days=14)


def event(kind: str, rec: dict, ts: str, **extra) -> dict:
    return {"event_type": kind, "notice_id": rec["id"], "title": rec["title"], "category": rec.get("category"),
            "published_date": rec["published_date"], "url": rec["url"], "ts": ts,
            "historical": is_historical(rec["published_date"]), **extra}


# --------------------------------------------------------------------------- core
def fetch_list(client: Client, path: str) -> list[dict]:
    """A list page, following /skip/N pagination when the page has it. Raises on an unreadable page."""
    r = client.get(path)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code} {BASE}{path}")
    items = parse_listing(r.text)
    for off in skip_offsets(r.text):
        sub = client.get(path.rstrip("/") + f"/skip/{off}")
        if sub.status_code != 200:
            raise RuntimeError(f"HTTP {sub.status_code} {path}/skip/{off}")
        items += parse_listing(sub.text)
    seen, out = set(), []
    for it in items:
        if it["id"] not in seen:
            seen.add(it["id"])
            out.append(it)
    return out


def list_year(client: Client, year: int) -> list[dict]:
    items = fetch_list(client, f"/newsroom.html/year/{year}")
    cat_of: dict[str, str] = {}
    for cid, name in CATS.items():
        for it in fetch_list(client, f"/newsroom.html/cat/{cid}/year/{year}"):
            cat_of.setdefault(it["id"], name)
    for it in items:
        it["category"] = cat_of.get(it["id"], "other")
    return items


def fetch_detail(client: Client, rec: dict) -> None:
    r = client.get(rec["url"])
    rec["last_checked_at"] = now_iso()
    if r.status_code != 200:
        rec["fetch_status"], rec["fetch_error"] = "error", f"HTTP {r.status_code}"
        return
    parsed = parse_detail(r.text)
    if not parsed:
        rec["fetch_status"], rec["fetch_error"] = "not_an_article", None
        return
    rec["fetch_status"], rec["fetch_error"] = "ok", None
    rec["body_text"], rec["attachments"] = parsed["body_text"], parsed["attachments"]
    rec["body_hash"], rec["content_hash"] = hashes(parsed)
    rec["body_length"], rec["attachment_count"] = len(parsed["body_text"]), len(parsed["attachments"])


def process_year(client: Client, year: int, events: list[dict], recheck_since: str | None, recheck_all: bool) -> dict:
    ts = now_iso()
    path = DATA / "notices" / f"{year}.json"
    stored = {r["id"]: r for r in read_json(path, [])}
    listing = list_year(client, year)
    st = {"year": year, "listed": len(listing), "stored": len(stored), "created": 0, "updated": 0,
          "removed": 0, "restored": 0, "errors": 0}
    if stored and not listing:
        raise RuntimeError(f"{year}: listing is empty but {len(stored)} items are stored; refusing to judge removals")
    listed_ids = {i["id"] for i in listing}
    gone = [r for r in stored.values() if r["id"] not in listed_ids and r.get("listed", True)]
    if stored and len(gone) > MAX_REMOVED_SHARE * len(stored) and len(gone) > 5:
        raise RuntimeError(f"{year}: {len(gone)} of {len(stored)} items vanished at once; looks like a broken listing")

    for item in listing:
        rec = stored.get(item["id"])
        if rec is None:
            rec = {**item, "first_seen_at": ts, "last_changed_at": ts, "listed": True, "versions": []}
            fetch_detail(client, rec)
            stored[rec["id"]] = rec
            st["created"] += 1
            events.append(event("notice.created", rec, ts))
            continue
        rec["category"] = item["category"]
        if not rec.get("listed", True):
            rec["listed"], rec["last_changed_at"] = True, ts
            rec.pop("removed_at", None)
            st["restored"] += 1
            events.append(event("notice.restored", rec, ts))
        due = recheck_all or rec.get("fetch_status") != "ok" or (recheck_since and rec["published_date"] >= recheck_since)
        if due:
            before = {k: rec.get(k) for k in ("body_text", "body_hash", "content_hash", "attachments")}
            fetch_detail(client, rec)
            if rec.get("fetch_status") == "ok" and before["content_hash"] and rec["content_hash"] != before["content_hash"]:
                rec.setdefault("versions", []).append({"superseded_at": ts, "body_hash": before["body_hash"],
                    "content_hash": before["content_hash"], "body_text": before["body_text"],
                    "attachments": before["attachments"]})
                rec["versions"] = rec["versions"][-MAX_VERSIONS:]
                rec["last_changed_at"] = ts
                st["updated"] += 1
                events.append(event("notice.updated", rec, ts, previous_content_hash=before["content_hash"]))
        if rec.get("fetch_status") == "error":
            st["errors"] += 1

    for rec in gone:                         # retraction capture: record how the page answers right now
        probe = client.get(rec["url"])
        rec["listed"], rec["removed_at"], rec["last_changed_at"] = False, ts, ts
        rec["removal_check"] = {"http_status": probe.status_code, "checked_at": ts,
                                "still_readable": probe.status_code == 200 and parse_detail(probe.text) is not None}
        st["removed"] += 1
        events.append(event("notice.removed", rec, ts, http_status=probe.status_code))

    write_json(path, sorted(stored.values(), key=lambda r: (r["published_date"], r["id"]), reverse=True))
    st["stored"] = len(stored)
    return st


RSS_PATH = "/newsroom_rss.html"


def parse_rss(xml: bytes) -> list[dict]:
    """Items of the site's published RSS feed (latest ~20): id, title, date, url. No body, no category."""
    import xml.etree.ElementTree as ET
    items = []
    for it in ET.fromstring(xml).iter("item"):
        link = (it.findtext("link") or "").strip()
        m = re.search(r"/news\.html/id/(\d+)", link)
        try:
            pub = datetime.strptime(" ".join((it.findtext("pubDate") or "").split()[:3]), "%d %b %Y").date()
        except ValueError:
            continue
        if m:
            items.append({"id": m.group(1), "title": clean(it.findtext("title") or ""), "published_date": pub.isoformat(),
                          "year": pub.year, "url": f"{BASE}/news.html/id/{m.group(1)}"})
    return items


def rss_fallback(client: Client, events: list[dict]) -> dict:
    """When the HTML pages are blocked, learn of NEW announcements from the site's own RSS feed.

    The feed is published for programs to read; this is not a way around a challenge: if the feed is challenged too the
    run just stays blocked. New items are stored as stubs (title, date, link; `fetch_status: pending`, `via: rss`) and the
    next normal run fills in the body and category. Nothing is ever judged removed from a 20-item feed."""
    try:
        resp = client.get(RSS_PATH)
        if resp.status_code != 200:
            return {"ok": False, "reason": f"HTTP {resp.status_code}", "new": 0}
        feed = parse_rss(resp.content)
    except Blocked as e:
        return {"ok": False, "reason": str(e), "new": 0}
    except Exception as e:
        return {"ok": False, "reason": f"{type(e).__name__}: {e}", "new": 0}
    if not feed:
        return {"ok": False, "reason": "feed had no readable items", "new": 0}
    ts, new, by_year = now_iso(), 0, {}
    for it in feed:
        y = it["year"]
        if y not in by_year:
            by_year[y] = {r["id"]: r for r in read_json(DATA / "notices" / f"{y}.json", [])}
        if it["id"] in by_year[y]:
            continue
        rec = {**it, "category": "other", "first_seen_at": ts, "last_changed_at": ts, "last_checked_at": ts, "listed": True,
               "versions": [], "fetch_status": "pending", "fetch_error": None, "via": "rss"}
        by_year[y][rec["id"]] = rec
        events.append(event("notice.created", rec, ts, via="rss"))
        new += 1
    for y, recs in by_year.items():
        if any(r.get("via") == "rss" and r["first_seen_at"] == ts for r in recs.values()):
            write_json(DATA / "notices" / f"{y}.json",
                       sorted(recs.values(), key=lambda r: (r["published_date"], r["id"]), reverse=True))
    return {"ok": True, "new": new, "feed_items": len(feed), "newest": max(i["published_date"] for i in feed)}


def rebuild_index() -> int:
    rows = []
    for f in sorted((DATA / "notices").glob("*.json")):
        for r in read_json(f, []):
            slim = {k: v for k, v in r.items() if k not in ("body_text", "versions")}
            slim["version_count"] = len(r.get("versions", []))
            rows.append(slim)
    rows.sort(key=lambda r: (r["published_date"], r["id"]), reverse=True)
    write_json(DATA / "index.json", rows)
    return len(rows)


def append_events(events: list[dict]) -> None:
    if events:
        DATA.mkdir(parents=True, exist_ok=True)
        with (DATA / "changes.jsonl").open("a", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps(e, ensure_ascii=False, sort_keys=True) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help=f"every year since {FIRST_YEAR}")
    ap.add_argument("--years", help="e.g. 2025 or 2023-2026")
    ap.add_argument("--recheck-days", type=int, default=0, help="re-read items published in the last N days")
    ap.add_argument("--recheck-all", action="store_true")
    ap.add_argument("--delay", type=float, default=0.6)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    today = date.today()
    if args.years:
        a, _, b = args.years.partition("-")
        years = list(range(int(a), int(b or a) + 1))
    elif args.full:
        years = list(range(today.year, FIRST_YEAR - 1, -1))
    else:
        years = [today.year] + ([today.year - 1] if today.month <= 2 else [])
    since = (today - timedelta(days=args.recheck_days)).isoformat() if args.recheck_days else None

    client, events, problems, stats = Client(delay=args.delay), [], [], []
    blocked = False
    for y in years:
        try:
            st = process_year(client, y, events, since, args.recheck_all)
            stats.append(st)
            log.info("%s listed=%s stored=%s created=%s updated=%s removed=%s restored=%s errors=%s", y, st["listed"],
                     st["stored"], st["created"], st["updated"], st["removed"], st["restored"], st["errors"])
        except Blocked as e:                                     # every other year would be blocked too: stop, don't hammer
            blocked = True
            problems.append(f"{y}: {e}")
            log.warning("BLOCKED: %s", e)
            break
        except Exception as e:                                   # one bad year must not hide the others
            problems.append(f"{y}: {e}")
            log.error("%s FAILED: %s", y, e)
    rss = rss_fallback(client, events) if blocked else None
    if rss:
        log.info("RSS fallback: %s", rss)
    append_events(events)
    total = rebuild_index()
    prev = read_json(DATA / "health.json", {})
    health = {"ok": not problems, "blocked": blocked, "problems": problems, "checked_at": now_iso(),
              "last_success_at": now_iso() if not problems else prev.get("last_success_at"), "indexed": total,
              "years_checked": years}
    if rss:
        health["rss_fallback"] = rss
        health["partial_success_at"] = now_iso() if rss["ok"] else prev.get("partial_success_at")
    if blocked and prev.get("blocked") and prev.get("problems") == problems and not (rss and rss.get("new")):
        log.info("still blocked; health.json unchanged (keeps the repo quiet)")
    else:
        write_json(DATA / "health.json", health)
    # A block is expected from time to time and the next run recovers: it is not a failed run.
    # The workflow's freshness check turns red only after FRESH_LIMIT_HOURS without a success.
    return 0 if blocked else (1 if problems else 0)


if __name__ == "__main__":
    sys.exit(main())
