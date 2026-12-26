"""Source configuration (sources/*.toml) and the link allowlist.

Security: every URL that ends up in the feed must point at a domain the
maintainer listed for that source. Scraped pages or AI output can never
introduce a new domain; only a reviewed edit to sources/*.toml can.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .paths import SOURCES_DIR

# Platforms whose terms forbid automated access. Never fetched, whatever a
# source file says (see docs/data-sources.md). Linking to them is fine.
CRAWL_BLOCKLIST = ("perfectmind.com", "activecommunities.com", "teamsnap.com",
                   "rampinteractive.com", "uplifterinc.com")

MODES = ("auto", "manual")


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    mode: str
    link_domains: tuple[str, ...]
    reference_domains: tuple[str, ...] = ()
    pages: tuple[str, ...] = ()
    notes: str = ""

    def link_allowed(self, url: str) -> bool:
        """Official links (provider website, registration)."""
        return url_matches(url, self.link_domains)

    def reference_allowed(self, url: str) -> bool:
        """sourceURL may also point at a listed reference site."""
        return url_matches(url, self.link_domains + self.reference_domains)


def url_matches(url: str, entries: tuple[str, ...]) -> bool:
    """True if `url` is https and matches one entry.

    An entry is a domain ("example.com" matches example.com and *.example.com)
    or a host plus path prefix ("host.com/tenant/" matches only that path).
    """
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return False
    if parts.port not in (None, 443):
        return False
    host = parts.hostname.lower().rstrip(".")
    for entry in entries:
        domain, _, prefix = entry.lower().partition("/")
        if prefix:
            if host == domain and parts.path.lower().startswith("/" + prefix):
                return True
        elif host == domain or host.endswith("." + domain):
            return True
    return False


def crawl_blocked(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in CRAWL_BLOCKLIST)


def load_sources() -> dict[str, Source]:
    sources: dict[str, Source] = {}
    for path in sorted(SOURCES_DIR.glob("*.toml")):
        raw = tomllib.loads(path.read_text("utf-8"))
        source = Source(
            id=raw["id"],
            name=raw["name"],
            mode=raw["mode"],
            link_domains=tuple(raw.get("linkDomains", ())),
            reference_domains=tuple(raw.get("referenceDomains", ())),
            pages=tuple(raw.get("pages", ())),
            notes=raw.get("notes", ""),
        )
        if source.id != path.stem:
            raise ValueError(f"{path.name}: id '{source.id}' must match the file name")
        if source.mode not in MODES:
            raise ValueError(f"{path.name}: mode must be one of {MODES}")
        if not source.link_domains:
            raise ValueError(f"{path.name}: linkDomains is required")
        for page in source.pages:
            if not source.reference_allowed(page):
                raise ValueError(f"{path.name}: page {page} is outside the listed domains")
        sources[source.id] = source
    return sources
