"""Classify published work addresses and match them to names."""
from __future__ import annotations
import re
import unicodedata

ROLE_LOCALS = {"info", "contact", "contactus", "sales", "support", "hello", "hi", "admin", "enquiry", "enquiries", "inquiry",
               "inquiries", "care", "office", "hr", "career", "careers", "jobs", "mail", "help", "team", "marketing", "accounts",
               "billing", "service", "services", "business", "bd", "press", "media", "feedback", "reception", "admissions",
               "principal", "director", "ceo", "founder", "md", "customercare", "webmaster", "export", "orders", "booking"}
FREE = {"gmail.com", "yahoo.com", "yahoo.in", "yahoo.co.in", "outlook.com", "hotmail.com", "rediffmail.com", "live.com",
        "icloud.com", "proton.me", "protonmail.com", "aol.com", "ymail.com", "msn.com"}

PATTERNS = {
    "first.last": lambda f, l: f"{f}.{l}", "first": lambda f, l: f, "flast": lambda f, l: f"{f[0]}{l}",
    "firstlast": lambda f, l: f"{f}{l}", "firstl": lambda f, l: f"{f}{l[0]}", "first_last": lambda f, l: f"{f}_{l}",
    "f.last": lambda f, l: f"{f[0]}.{l}", "last.first": lambda f, l: f"{l}.{f}", "last": lambda f, l: l,
}
SENIOR = re.compile(r"founder|owner|ceo|managing|md\b|proprietor|president|chairman|partner|principal", re.I)
MID = re.compile(r"director|head|chief|vp|vice|manager|dean", re.I)


def is_role(local: str) -> bool:
    return local in ROLE_LOCALS or re.split(r"[._\-0-9]", local)[0] in ROLE_LOCALS


def _ascii(s: str) -> str:
    return re.sub(r"[^a-z]", "", unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower())


def split_name(name: str):
    toks = [t for t in re.sub(r"^(dr|mr|mrs|ms|prof|shri|smt)\.?\s+", "", name.strip(), flags=re.I).split() if t]
    if len(toks) < 2: return None
    f, l = _ascii(toks[0]), _ascii(toks[-1])
    return (f, l) if len(f) >= 2 and len(l) >= 2 else None


def detect_pattern(local: str, name: str):
    fl = split_name(name)
    if not fl: return None
    for k, fn in PATTERNS.items():
        if k in ("first", "last"): continue
        if fn(*fl) == local: return k
    return None


def person_rank(p: dict) -> int:
    t = p.get("title", "")
    return 0 if SENIOR.search(t) else 1 if MID.search(t) else 2
