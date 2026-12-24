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
