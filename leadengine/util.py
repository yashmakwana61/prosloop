from __future__ import annotations
import re
from urllib.parse import urlparse
import tldextract

_ext = tldextract.TLDExtract(suffix_list_urls=())  # bundled suffix snapshot, no network

BLOCKED = {
    "google.com", "bing.com", "duckduckgo.com", "yahoo.com", "facebook.com", "instagram.com",
    "twitter.com", "x.com", "youtube.com", "wikipedia.org", "pinterest.com", "reddit.com",
    "quora.com", "medium.com", "amazon.com", "amazon.in", "flipkart.com", "glassdoor.com",
    "indeed.com", "naukri.com", "tripadvisor.com", "yelp.com", "crunchbase.com", "zoominfo.com",
    "apollo.io", "rocketreach.co", "github.com", "gitlab.com", "play.google.com", "apple.com",
    "microsoft.com", "wordpress.com", "blogspot.com", "tumblr.com", "scribd.com", "slideshare.net",
    "issuu.com", "forbes.com", "economictimes.com", "timesofindia.com", "livemint.com",
    "ambitionbox.com", "comparably.com", "owler.com", "dnb.com", "tofler.in", "zaubacorp.com",
    "thecompanycheck.com", "mapquest.com", "maps.google.com", "t.me", "wa.me", "whatsapp.com",
}
DIRECTORIES = {
    "justdial.com", "indiamart.com", "tradeindia.com", "clutch.co", "goodfirms.co", "sulekha.com",
    "yellowpages.com", "g2.com", "exportersindia.com", "thomasnet.com", "manta.com", "bbb.org",
    "designrush.com", "sortlist.com", "themanifest.com", "capterra.com", "softwareadvice.com",
    "yellowpages.in", "asklaila.com", "bizvibe.com", "kompass.com", "europages.com",
}
LISTING_TITLE = re.compile(r"\b(top|best)\s+\d+|\blist of\b|\bdirectory\b|\btop\s+\d+\b|\b\d+\s+best\b", re.I)


def reg_domain(url_or_host: str) -> str:
    s = (url_or_host or "").strip()
    host = urlparse(s).netloc if "://" in s else s
    host = host.split("@")[-1].split(":")[0].lower()
    if not host:
        return ""
    e = _ext(host)
    if e.suffix and e.domain:
        return f"{e.domain}.{e.suffix}"
    return host


def is_blocked(domain: str, extra=()) -> bool:
    return domain in BLOCKED or domain in set(x.lower() for x in extra) or domain.endswith(".gov") or domain.endswith(".gov.in") or domain.endswith(".edu")


def is_directory(domain: str) -> bool:
    return domain in DIRECTORIES


def base_url(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme or 'https'}://{p.netloc}"
