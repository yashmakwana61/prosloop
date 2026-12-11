from __future__ import annotations
import re
from .enrich import person_rank


def _match(term: str, words: set, text: str) -> bool:
    t = term.lower().strip()
    return bool(t) and (t in text or all(w in words for w in re.findall(r"[a-z0-9]+", t)))


def fit_score(icp, text: str, people, contacts) -> tuple[float, dict]:
    text = (text or "").lower()
    words = set(re.findall(r"[a-z0-9]+", text))
    terms = [t for t in icp.industries + icp.keywords if t]
    found = sum(1 for t in terms if _match(t, words, text))
    kw = min(1.0, found / max(1, min(len(terms), 4))) if terms else 0.5
    geos = [g.lower() for g in icp.geographies]
    geo = 1.0 if not geos else float(any(g in text for g in geos))
    dm = 1.0 if any(person_rank(p) == 0 for p in people) else 0.6 if any(person_rank(p) == 1 for p in people) else 0.3 if people else 0.0
    em = max((c["confidence"] for c in contacts if c["kind"] == "email"), default=0.0)
    score = 100 * (0.35 * kw + 0.15 * geo + 0.2 * dm + 0.3 * min(em / 0.85, 1))
    return round(score, 1), {"keyword_match": round(kw, 2), "geo_match": geo, "decision_maker": dm, "best_email_conf": em}
