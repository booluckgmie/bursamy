"""Read-only JSON API over data/ (Bursa Malaysia newsroom mirror). Never scrapes; the collector commits data/."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

DATA = Path(os.environ.get("BURSA_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
Category = Literal["financial-result", "annual-report", "entitlement", "corporate-info", "shareholding",
                   "listing-circular", "circular", "announcement", "other"]

app = FastAPI(title="Bursa Malaysia Newsroom API (unofficial)", version="1.0",
              description="Unofficial mirror of https://bursa.listedcompany.com/newsroom.html. "
                          "Always confirm against the source `url` on each record.")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"])


@lru_cache(maxsize=32)
def _load(name: str, mtime: float):
    p = DATA / name
    if name.endswith(".jsonl"):
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []
    if not p.exists():
        return [] if name in ("index.json",) or name.startswith("notices/") else {}
    return json.loads(p.read_text(encoding="utf-8"))


def load(name: str):
    p = DATA / name
    return _load(name, p.stat().st_mtime if p.exists() else 0.0)


def _freshness(h: dict) -> dict:
    ts, age = h.get("last_success_at"), None
    if ts:
        age = round((datetime.now(timezone.utc) - datetime.fromisoformat(ts)).total_seconds() / 86400, 2)
    return {"last_success_at": ts, "age_days": age}


@app.get("/")
def root():
    return {"name": app.title, "docs": "/docs",
            "endpoints": ["/info", "/health", "/years", "/notices", "/notices/{id}", "/changes"]}


@app.get("/info")
def info():
    idx, h = load("index.json"), load("health.json")
    by_cat: dict[str, int] = {}
    for r in idx:
        by_cat[r.get("category", "other")] = by_cat.get(r.get("category", "other"), 0) + 1
    return {"name": app.title, "notices": len(idx), "unlisted": sum(1 for r in idx if not r.get("listed", True)),
            "by_category": by_cat, "newest": max((r["published_date"] for r in idx), default=None),
            "data_updated_at": h.get("checked_at"), **_freshness(h)}


@app.get("/health")
def health():
    h = load("health.json")
    return {**h, **_freshness(h)}


@app.get("/years")
def years():
    out: dict[str, int] = {}
    for r in load("index.json"):
        out[str(r["year"])] = out.get(str(r["year"]), 0) + 1
    return {"total_stored": sum(out.values()), "years": dict(sorted(out.items(), reverse=True))}


@app.get("/notices")
def notices(q: str | None = Query(None, description="substring of the title"),
            year: int | None = None,
            category: Category | None = None,
            date_from: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
            date_to: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
            has_attachments: bool | None = None,
            include_removed: bool = False,
            sort: Literal["newest", "oldest"] = "newest",
            limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    rows = load("index.json")
    if not include_removed:
        rows = [r for r in rows if r.get("listed", True)]
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in r["title"].lower()]
    if year:
        rows = [r for r in rows if r["year"] == year]
    if category:
        rows = [r for r in rows if r.get("category") == category]
    if date_from:
        rows = [r for r in rows if r["published_date"] >= date_from]
    if date_to:
        rows = [r for r in rows if r["published_date"] <= date_to]
    if has_attachments is not None:
        rows = [r for r in rows if bool(r.get("attachment_count")) == has_attachments]
    rows = sorted(rows, key=lambda r: (r["published_date"], r["id"]), reverse=(sort == "newest"))
    return {"total": len(rows), "limit": limit, "offset": offset, "data": rows[offset:offset + limit]}


@app.get("/notices/{notice_id}")
def notice(notice_id: str, include_versions: bool = False):
    summary = next((r for r in load("index.json") if r["id"] == notice_id), None)
    if not summary:
        raise HTTPException(404, "unknown notice id")
    for r in load(f"notices/{summary['year']}.json"):
        if r["id"] == notice_id:
            if not include_versions:
                r = {**{k: v for k, v in r.items() if k != "versions"}, "version_count": len(r.get("versions", []))}
            return r
    raise HTTPException(404, "record missing from year file")


@app.get("/changes")
def changes(since: str | None = Query(None, description="ISO timestamp; only newer events"),
            event_type: Literal["notice.created", "notice.updated", "notice.removed", "notice.restored"] | None = None,
            include_historical: bool = False, limit: int = Query(100, ge=1, le=500)):
    ev = load("changes.jsonl")
    if not include_historical:
        ev = [e for e in ev if not e.get("historical")]
    if event_type:
        ev = [e for e in ev if e["event_type"] == event_type]
    if since:
        ev = [e for e in ev if e["ts"] > since]
    ev = sorted(ev, key=lambda e: e["ts"], reverse=True)
    return {"total": len(ev), "data": ev[:limit]}
