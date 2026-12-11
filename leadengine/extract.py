"""HTML -> structured contact data: emails (incl. obfuscated), phones, socials, people, company meta."""
from __future__ import annotations
import html as htmllib
import json, re
from urllib.parse import urljoin, urlparse, unquote
from bs4 import BeautifulSoup

# ---------- emails ----------
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
EMAIL_FULL = re.compile(r"[a-z0-9._%+\-]+@[a-z0-9\-]+(?:\.[a-z0-9\-]+)*\.[a-z]{2,}")
SPELLED = re.compile(r"\b([A-Za-z0-9._%+\-]+)\s+at\s+([A-Za-z0-9\-]+(?:\s+dot\s+[A-Za-z0-9\-]+)+)\b", re.I)
BAD_DOMAINS = ("example.com", "domain.com", "email.com", "yourdomain.com", "yoursite.com", "mysite.com",
               "sentry.io", "wixpress.com", "godaddy.com", "schema.org", "w3.org", "test.com")
BAD_SUFFIX = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js", ".woff", ".woff2", ".ico", ".mp4")
METHOD_RANK = {"raw": 0, "text": 1, "cf": 2, "jsonld": 3, "mailto": 4}


def clean_email(e: str):
    e = (e or "").strip(".,;:()<>[]'\"\\/ ").lower()
    if e.startswith("u003e"):
        e = e[5:]
    if not EMAIL_FULL.fullmatch(e):
        return None
    local, _, dom = e.partition("@")
    if e.endswith(BAD_SUFFIX) or any(dom == b or dom.endswith("." + b) for b in BAD_DOMAINS):
        return None
    if len(local) > 64 or ".." in e or dom.rsplit(".", 1)[-1].isdigit():
        return None
    return e


def find_emails(text: str) -> list[str]:
    t = htmllib.unescape(text or "")
    t = re.sub(r"\s*[\[\(\{]\s*at\s*[\]\)\}]\s*", "@", t, flags=re.I)
    t = re.sub(r"\s*[\[\(\{]\s*dot\s*[\]\)\}]\s*", ".", t, flags=re.I)
    t = SPELLED.sub(lambda m: m.group(1) + "@" + re.sub(r"\s+dot\s+", ".", m.group(2), flags=re.I), t)
    out = []
    for m in EMAIL_RE.findall(t):
        e = clean_email(m)
        if e and e not in out:
            out.append(e)
    return out


def decode_cf(h: str):
    try:
        b = bytes.fromhex(h)
        return bytes(x ^ b[0] for x in b[1:]).decode()
    except Exception:
        return None


# ---------- phones / socials ----------
PHONE_CTX = re.compile(r"(?i)(?:phone|call|tel|mobile|mob|whatsapp|contact|ph)\b[^\d+\n]{0,15}(\+?\d[\d\s\-().]{8,17}\d)")
SOCIAL_HOSTS = {
    "linkedin.com": None, "twitter.com": "twitter", "x.com": "twitter", "facebook.com": "facebook",
    "instagram.com": "instagram", "youtube.com": "youtube", "wa.me": "whatsapp",
}


def norm_phone(s: str):
    s = (s or "").strip()
    digits = re.sub(r"\D", "", s)
    if not 10 <= len(digits) <= 13:
        return None
    return ("+" if s.startswith("+") else "") + digits


def _social_key(href: str):
    p = urlparse(href)
    host = p.netloc.lower().removeprefix("www.")
    path = p.path.lower()
    if host not in SOCIAL_HOSTS and not host.endswith(".linkedin.com"):
        return None
    if any(x in path for x in ("share", "sharer", "intent", "login", "dialog")) or path in ("", "/"):
        return None
    if "linkedin.com" in host:
        if path.startswith("/company") or path.startswith("/school"):
            return "linkedin_company"
        if path.startswith("/in/"):
            return "linkedin_person"
        return None
    return SOCIAL_HOSTS[host]


# ---------- people ----------
ROLE_RE = re.compile(
    r"\b(co-?\s?founders?|founders?|ceo|cto|coo|cfo|cmo|cio|chief [a-z]+ officer|owner|proprietor|president|"
    r"vice[- ]president|vp|managing (?:director|partner)|directors?|head of [a-z ]+|general manager|manager|"
    r"partner|principal|chairman|chairperson|md|trustee|dean|registrar|administrator|superintendent|executive)\b", re.I)
STOP = set("""our team contact about us read more the and meet leadership management board directors of for with get in touch
call email phone address home services products careers blog news privacy policy terms view profile linkedin twitter facebook
message send submit learn join apply welcome why what who how we you your page all rights reserved copyright founder ceo cto coo
cfo cmo director manager head chief president partner owner officer executive vp md principal co-founder cofounder senior junior
associate lead sales marketing support hr human resources engineering operations our-team company members staff people""".split())
HONORIFIC = re.compile(r"^(dr|mr|mrs|ms|prof|er|ar|ca|cs|shri|smt)\.?\s+", re.I)


def make_title_re(extra=()):
    extra = [re.escape(t.strip()) for t in extra if t and t.strip()]
    if not extra:
        return ROLE_RE
    return re.compile(ROLE_RE.pattern + "|\\b(?:" + "|".join(extra) + ")\\b", re.I)


def looks_like_name(s: str):
    s = HONORIFIC.sub("", (s or "").strip(" ,.-–—|:•·"))
    if s.isupper():
        s = s.title()
    toks = s.split()
    if not 2 <= len(toks) <= 4:
        return None
    for t in toks:
        t2 = t.strip(".,")
        if not t2 or not t2[0].isupper() or not all(c.isalpha() or c in ".'-" for c in t2):
            return None
        if t2.lower() in STOP:
            return None
    return " ".join(toks)


def is_title(line: str, title_re=ROLE_RE) -> bool:
    return len(line) <= 80 and len(line.split()) <= 9 and bool(title_re.search(line)) and not line.endswith(".")


_SPLIT = re.compile(r"\s[-–—|]\s|,\s|:\s")


def people_from_lines(lines, title_re=ROLE_RE):
    found = {}

    def add(name, title):
        found.setdefault(name.lower(), {"name": name, "title": title.strip(" ,.-–—|:")})

    for i, l in enumerate(lines):
        parts = _SPLIT.split(l, maxsplit=1)
        if len(parts) == 2:
            n = looks_like_name(parts[0])
            if n and is_title(parts[1], title_re):
                add(n, parts[1]); continue
            n = looks_like_name(parts[1])
            if n and is_title(parts[0], title_re):
                add(n, parts[0]); continue
        if is_title(l, title_re) and not looks_like_name(l):
            for j in (i - 1, i + 1):
                if 0 <= j < len(lines) and not is_title(lines[j], title_re):
                    n = looks_like_name(lines[j])
                    if n:
                        add(n, l); break
    return list(found.values())


def parse_linkedin_result(title: str, url: str):
    """Search-result title like 'Name - Title - Company | LinkedIn' -> person hint. The profile itself is never fetched."""
    if "linkedin.com/in/" not in url:
        return None
    t = re.sub(r"\s*[|\-–]\s*LinkedIn.*$", "", title or "", flags=re.I)
    parts = re.split(r"\s[-–—]\s", t)
    name = looks_like_name(parts[0]) if parts else None
    if not name:
        return None
    job, company = "", ""
    if len(parts) >= 3:
        job, company = parts[1], " - ".join(parts[2:])
    elif len(parts) == 2:
        if is_title(parts[1]): job = parts[1]
        else: company = parts[1]
    return {"name": name, "title": job.strip(), "company": company.strip(), "linkedin": url.split("?")[0]}


# ---------- page extraction ----------
def _walk(o, fn):
    if isinstance(o, dict):
        fn(o)
        for v in o.values(): _walk(v, fn)
    elif isinstance(o, list):
        for v in o: _walk(v, fn)


def extract_page(raw: str, url: str = "", title_re=ROLE_RE) -> dict:
    soup = BeautifulSoup(raw or "", "lxml")
    emails: dict[str, str] = {}
    phones: list[str] = []
    socials: dict[str, list] = {}
    people: dict[str, dict] = {}

    def add_email(e, m):
        e = clean_email(e)
        if e and (e not in emails or METHOD_RANK[m] > METHOD_RANK[emails[e]]):
            emails[e] = m

    def add_phone(p):
        p = norm_phone(p)
        if p and p not in phones: phones.append(p)

    for a in soup.find_all("a", href=True):
        h, hl = a["href"].strip(), a["href"].strip().lower()
        if hl.startswith("mailto:"):
            for part in unquote(h[7:].split("?")[0]).split(","):
                for e in find_emails(part): add_email(e, "mailto")
        elif hl.startswith("tel:"):
            add_phone(unquote(h[4:]))
        elif "/cdn-cgi/l/email-protection#" in h:
            d = decode_cf(h.split("#")[-1])
            if d: add_email(d, "cf")
        elif hl.startswith("http"):
            k = _social_key(h)
            if k:
                u = h.split("?")[0].rstrip("/")
                if u not in socials.setdefault(k, []): socials[k].append(u)
    for el in soup.find_all(attrs={"data-cfemail": True}):
        d = decode_cf(el["data-cfemail"])
        if d: add_email(d, "cf")

    org_name = ""
    def ld(d):
        nonlocal org_name
        t = d.get("@type"); t = t if isinstance(t, list) else [t]
        if isinstance(d.get("email"), str): add_email(d["email"].replace("mailto:", ""), "jsonld")
        if isinstance(d.get("telephone"), str): add_phone(d["telephone"])
        if "Person" in t and isinstance(d.get("name"), str):
            n = looks_like_name(d["name"])
            if n and isinstance(d.get("jobTitle"), str):
                people.setdefault(n.lower(), {"name": n, "title": d["jobTitle"]})
        if any(x in ("Organization", "LocalBusiness", "Corporation", "EducationalOrganization") for x in t if x) and isinstance(d.get("name"), str):
            org_name = org_name or d["name"]
    for sc in soup.find_all("script", type=lambda v: v and "ld+json" in v):
        try: _walk(json.loads(sc.string or sc.get_text() or "null"), ld)
        except Exception: pass

    meta = lambda **kw: (soup.find("meta", attrs=kw) or {}).get("content", "") if soup.find("meta", attrs=kw) else ""
    site = meta(property="og:site_name") or org_name
    if not site and soup.title and soup.title.string:
        parts = [p.strip() for p in re.split(r"\s[|\-–—:]\s", soup.title.string) if p.strip()]
        parts = [p for p in parts if p.lower() not in ("home", "welcome", "homepage", "official website", "official site")]
        site = parts[0] if parts else ""
    desc = meta(name="description") or meta(property="og:description")

    for t in soup(["script", "style", "noscript", "svg", "template"]):
        t.decompose()
    text = soup.get_text("\n")
    lines = [re.sub(r"\s+", " ", l).strip() for l in text.split("\n")]
    lines = [l for l in lines if l]

    for e in find_emails(text): add_email(e, "text")
    for e in find_emails(raw or ""): add_email(e, "raw")
    for m in PHONE_CTX.findall(text): add_phone(m)
    for p in people_from_lines(lines, title_re): people.setdefault(p["name"].lower(), p)

    return {
        "name": site.strip(), "description": desc.strip(),
        "emails": [{"email": e, "method": m} for e, m in emails.items()],
        "phones": phones, "socials": socials, "people": list(people.values()),
        "text": " ".join(lines)[:30000],
    }


# ---------- link discovery ----------
HINTS = [
    (0, ("contact", "reach-us", "get-in-touch", "enquir", "inquir")),
    (1, ("team", "leadership", "management", "people", "founder", "our-story", "board", "directors", "faculty", "staff")),
    (2, ("about", "company", "who-we-are")),
    (3, ("support", "help")),
    (4, ("impressum", "legal")),
]
SKIP_EXT = (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".svg", ".zip", ".doc", ".docx", ".xls", ".xlsx", ".mp4")


def find_contact_links(raw: str, base: str, limit: int = 4) -> list[str]:
    soup = BeautifulSoup(raw or "", "lxml")
    host = urlparse(base).netloc.lower().removeprefix("www.")
    best: dict[str, tuple] = {}
    for a in soup.find_all("a", href=True):
        h = a["href"].strip()
        if h.startswith(("mailto:", "tel:", "javascript:", "#")): continue
        u = urljoin(base, h).split("#")[0]
        p = urlparse(u)
        if p.netloc.lower().removeprefix("www.") != host or p.path.lower().endswith(SKIP_EXT): continue
        path = p.path.lower()
        if "blog" in path or path.count("/") > 3: continue
        hay = path + " " + a.get_text(" ").lower()
        for prio, keys in HINTS:
            if any(k in hay for k in keys):
                cur = best.get(u)
                if not cur or prio < cur[0]: best[u] = (prio, len(path))
                break
    return [u for u, _ in sorted(best.items(), key=lambda kv: kv[1])][:limit]
