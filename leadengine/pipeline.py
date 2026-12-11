from __future__ import annotations
import itertools, logging, re
from . import util, extract as ex

log = logging.getLogger("leadengine")
GUESS_PATHS = ["/contact", "/contact-us", "/about", "/about-us", "/team"]


def _q(s):  return re.sub(r"\s+", " ", s).strip()
def _dedupe(it): return list(dict.fromkeys(x for x in it if x))


def build_queries(icp, max_queries=24, extra=()):
    inds = icp.industries or icp.keywords or [icp.name]
    geos = icp.geographies or [""]
    tpl = ["{i} companies {g}", "{i} {g} contact us email", "{i} {g} about us our team", "best {i} {g}", "{i} {g} directory list of companies"]
    groups = [[_q(t.format(i=i, g=g)) for i in inds for g in geos] for t in tpl]
    if icp.industries:
        groups += [[_q(f"{k} {i} {g}") for i in inds for g in geos] for k in icp.keywords]
    else:
        groups += [[_q(f"{k} {g}") for g in geos] for k in icp.keywords]
    company = _dedupe(list(extra) + [q for grp in itertools.zip_longest(*groups) for q in grp])
    person_groups = [[_q(f'site:linkedin.com/in "{t}" {i} {g}') for i in inds for g in geos] for t in icp.titles[:4]]
    person = _dedupe(q for grp in itertools.zip_longest(*person_groups) for q in grp)
    n_person = max_queries // 4 if icp.titles else 0
    return company[: max_queries - n_person] + person[:n_person]


def collect_candidates(queries, searcher, icp, settings, fetcher):
    cands, hints, listings = {}, [], []
    for q in queries:
        for rank, r in enumerate(searcher.search(q, settings.results_per_query)):
            url, dom = r["url"], util.reg_domain(r["url"])
            if "linkedin.com" in dom:
                h = ex.parse_linkedin_result(r["title"], url)
                if h: hints.append(h)
                continue
            if not dom or util.is_blocked(dom, icp.exclude_domains): continue
            if util.is_directory(dom) or (util.LISTING_TITLE.search(r["title"] or "") and not re.search(r"\.(ac|edu)\.", dom)):
                listings.append(url); continue
            c = cands.setdefault(dom, {"domain": dom, "base_url": util.base_url(url), "title": r["title"], "snippet": r["snippet"], "hits": 0, "rank": 0.0})
            if url.startswith("https://") and util.base_url(url) == c["base_url"]:
                c.setdefault("result_url", url)
            c["hits"] += 1; c["rank"] += 1 / (rank + 1)
        if len(cands) >= settings.max_companies * 3: break
    if settings.follow_directories:
        for url in _dedupe(listings)[:8]:
            res = fetcher.get(url)
            if not res: continue
            from bs4 import BeautifulSoup
            own = util.reg_domain(url)
            for a in BeautifulSoup(res[1], "lxml").find_all("a", href=True):
                h = a["href"]
                if not h.startswith("http"): continue
                d = util.reg_domain(h)
                if d == own or util.is_blocked(d, icp.exclude_domains) or util.is_directory(d) or "linkedin" in d: continue
                c = cands.setdefault(d, {"domain": d, "base_url": util.base_url(h), "title": a.get_text(" ", strip=True)[:80], "snippet": "", "hits": 0, "rank": 0.0})
                c["hits"] += 0.5
    return cands, hints


def crawl_company(cand, fetcher, settings, title_re):
    out = {"name": "", "description": "", "emails": [], "phones": [], "socials": {}, "people": [], "text": "", "pages": [], "url": cand["base_url"]}
    start = cand.get("result_url", cand["base_url"])
    first = fetcher.get(start)
    if not first and start != cand["base_url"]:
        first = fetcher.get(cand["base_url"])
    if not first: return None
    final, raw = first
    visited, queue = set(), [(final, raw)]
    links = ex.find_contact_links(raw, final, limit=settings.max_pages - 1)
    for g in GUESS_PATHS:
        if len(links) >= min(3, settings.max_pages - 1): break
        u = util.base_url(final) + g
        if u not in links and u.rstrip("/") not in {l.rstrip("/") for l in links}: links.append(u)
    out["url"] = util.base_url(final)
    n = 0
    while queue or links:
        if queue: url, html = queue.pop(0)
        else:
            if n >= settings.max_pages: break
            url = links.pop(0)
            if url in visited: continue
            res = fetcher.get(url)
            if not res: continue
            url, html = res
        if url in visited: continue
        visited.add(url); n += 1
        d = ex.extract_page(html, url, title_re)
        out["pages"].append(url)
        out["name"] = out["name"] or d["name"]
        out["description"] = out["description"] or d["description"]
        out["emails"] += [{**e, "source": url} for e in d["emails"]]
        out["phones"] += [p for p in d["phones"] if p not in out["phones"]]
        for k, v in d["socials"].items():
            out["socials"].setdefault(k, [])
            out["socials"][k] += [u for u in v if u not in out["socials"][k]]
        out["people"] += [{**p, "source": url, "source_method": "page"} for p in d["people"]]
        out["text"] += " " + d["text"]
    out["text"] = out["text"][:60000]
    return out
