# Bursa Malaysia Newsroom API (unofficial)

Mirrors <https://bursa.listedcompany.com/newsroom.html> (Bursa Malaysia Berhad's investor-relations announcements)
into versioned JSON and serves it as a read-only JSON API. Not affiliated with Bursa Malaysia; confirm against each record's `url`.

```
GitHub Actions (cron)        GitHub repo             Vercel
scraper/collect.py ─commit─▶ data/*.json ─push─▶ api/index.py (FastAPI)
```

| Endpoint | Purpose |
|---|---|
| `/notices` | list/search: `q` (title), `year`, `category`, `date_from`, `date_to`, `has_attachments`, `include_removed`, `sort`, `limit` (<=200), `offset` |
| `/notices/{id}` | full record with body text; `?include_versions=true` adds superseded versions |
| `/changes` | event log: `notice.created / updated / removed / restored` |
| `/years`, `/info`, `/health` | counts, coverage, freshness (`age_days`) |

Categories: `financial-result, annual-report, entitlement, corporate-info, shareholding, listing-circular, circular, announcement, other`.

## How the source is read
Server-rendered HTML; robots.txt allows generic crawlers. A year is one page (`/newsroom.html/year/YYYY`); the category of each
item comes from `/newsroom.html/cat/<id>/year/YYYY`; text from `/news.html/id/N`.

## Integrity and retractions
* Every record stores `body_hash` and `content_hash` (SHA-256).
* An edited item keeps its old text in `versions` (never overwritten).
* An item that leaves the listing is **not deleted**: `listed=false`, `removed_at`, and `removal_check.http_status` (did the page 404 or stay up?) plus a `notice.removed` event.
* A listing that is empty, or loses >20% of a year at once, aborts that year instead of mass-flagging removals.

## Run
```
pip install -r requirements-scraper.txt
python -m scraper.collect --years 2026      # or --full, --recheck-days 45
python -m unittest discover -s tests -t .
```

## When Bursa blocks the collector
Bursa's site sits behind AWS WAF bot protection and sometimes answers with a challenge (`HTTP 202`, header `x-amzn-waf-action: challenge`, empty body) instead of the page, notably to GitHub's runners. The collector does not try to get past it. It recognises the challenge, stops after the first request (no retries), and records it in `data/health.json` (`blocked: true`, `problems`), leaving `last_success_at` and all stored notices as they were. A blocked run exits 0, and `health.json` is rewritten only when the state changes, so a long block does not fill the repo with commits.

The scheduled run turns red only when there has been no success for 36 hours (`python -m scraper.check_freshness`). The discovery run is twice a day; `/health` shows `blocked` and `age_days`. For a lasting fix, ask Bursa for an official feed or an allowlist for this crawler.

## Local updates (when GitHub's runners are blocked)
Bursa's firewall answers GitHub-hosted runners with a bot challenge (HTTP 202) and the collector stops, by design. Normal
connections are served, so run the same collector from a PC and push the data:

```
powershell -ExecutionPolicy Bypass -File update_local.ps1
```

Every 2 hours (Windows Task Scheduler, run as your user):

```
schtasks /Create /SC HOURLY /MO 2 /TN "bursamy-update" /TR "powershell -NoProfile -ExecutionPolicy Bypass -File D:\Project\api-project\bursa-release\update_local.ps1"
```

## RSS fallback (when GitHub's runners are blocked and the PC is off)
If the HTML pages are challenged, the collector reads the site's own RSS feed (`/newsroom_rss.html`, the latest ~20 items) and
stores any new announcement as a **stub**: title, date and link, `fetch_status: pending`, `via: rss`, no body or category
(`category: other`). The next normal run (for example `update_local.ps1`) lists the year, reads the page and completes the stub.
The feed is never used to judge removals, an edited item is never overwritten from it, and if the feed is challenged too the
run just stays blocked. `data/health.json` then carries `rss_fallback` and `partial_success_at`.
