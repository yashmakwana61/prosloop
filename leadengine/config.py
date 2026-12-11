from __future__ import annotations
from dataclasses import dataclass, field, fields
import yaml


def _listify(v):
    if v is None:
        return []
    if isinstance(v, str):
        return [x.strip() for x in v.split(",") if x.strip()]
    return list(v)


@dataclass
class ICP:
    name: str = "icp"
    industries: list = field(default_factory=list)
    keywords: list = field(default_factory=list)
    geographies: list = field(default_factory=list)
    titles: list = field(default_factory=lambda: ["Founder", "CEO", "Managing Director", "Owner", "Director"])
    exclude_domains: list = field(default_factory=list)
    notes: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "ICP":
        names = {f.name for f in fields(cls)}
        clean = {}
        for k, v in (d or {}).items():
            if k not in names:
                continue
            clean[k] = v if k in ("name", "notes") else _listify(v)
        icp = cls(**clean)
        if not icp.titles:
            icp.titles = cls().titles
        return icp

    @classmethod
    def from_file(cls, path: str) -> "ICP":
        with open(path, encoding="utf-8") as f:
            return cls.from_dict(yaml.safe_load(f) or {})


@dataclass
class Settings:
    backend: str = "ddgs"          # ddgs | searxng
    searxng_url: str = ""
    max_companies: int = 40
    max_queries: int = 24
    results_per_query: int = 20
    max_pages: int = 5             # pages crawled per company
    workers: int = 6
    fetch_delay: float = 1.0       # seconds between hits to the same host
    search_delay: float = 2.0      # seconds between search queries
    respect_robots: bool = True
    enrich_search: bool = True     # extra per-company searches (published emails, people)
    check_mx: bool = True
    smtp_verify: bool = False
    smtp_from: str = ""
    use_llm: bool = False
    follow_directories: bool = True
    refresh: bool = False
    out_dir: str = "out"
    db_path: str = "leads.db"
