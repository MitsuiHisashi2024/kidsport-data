"""Polite crawler with change detection.

    python -m kidsport.crawl [--source ID ...]

Fetches each source's listed pages, turns HTML into plain text, stores it in
snapshots/<source>/ and writes candidates/changes.json listing pages whose
text changed since the last snapshot.

Safety rules (enforced here, whatever a source file says):
  * never fetch a host on CRAWL_BLOCKLIST (platforms whose terms forbid bots)
  * obey robots.txt for our user agent (unreachable robots.txt => skip host)
  * https only; redirects must stay on the same host
  * at most one request per host per RATE_SECONDS
  * responses larger than MAX_BYTES or not HTML/text are discarded
  * the user agent carries no personal information
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import urllib.robotparser
from collections.abc import Callable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from .paths import CANDIDATES_DIR, SNAPSHOTS_DIR
from .sources import Source, crawl_blocked, load_sources

USER_AGENT = "KidSportDataBot/1.0 (youth sports program directory; respects robots.txt)"
ROBOTS_TOKEN = "KidSportDataBot"
TIMEOUT = 20
MAX_BYTES = 2 * 1024 * 1024
RATE_SECONDS = 1.0
MAX_TEXT_CHARS = 60_000
VANCOUVER = ZoneInfo("America/Vancouver")


class FetchError(Exception):
    pass


# ---------------------------------------------------------------- HTML -> text

_SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "iframe", "head", "form", "button"}
_BLOCK_TAGS = {"p", "div", "section", "article", "li", "ul", "ol", "tr", "table", "br", "h1", "h2",
               "h3", "h4", "h5", "h6", "header", "footer", "nav", "main", "aside", "dt", "dd", "hr"}


class _TextExtractor(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.parts: list[str] = []
        self.skip_depth = 0
        self.href: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self.skip_depth += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        if tag == "a":
            href = dict(attrs).get("href") or ""
            url = urljoin(self.base_url, href.strip())
            parts = urlsplit(url)
            # Cloudflare re-encrypts obfuscated email links on every page load; without
            # this, unchanged pages look "changed" every day.
            if parts.path.startswith("/cdn-cgi/l/email-protection"):
                url = parts._replace(fragment="", query="").geturl()
            self.href = url if parts.scheme == "https" else None

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS and self.skip_depth:
            self.skip_depth -= 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        if tag == "a" and self.href:
            # Keep link targets so the extractor can see registration URLs.
            self.parts.append(f" ({self.href})")
            self.href = None

    def handle_data(self, data):
        if not self.skip_depth:
            self.parts.append(data)


def html_to_text(html: str, base_url: str) -> str:
    parser = _TextExtractor(base_url)
    parser.feed(html)
    parser.close()
    text = unicodedata.normalize("NFC", "".join(parser.parts))
    # Drop control/invisible characters, collapse whitespace, keep line structure.
    text = "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs"))
    lines = (re.sub(r"[ \t ]+", " ", line).strip() for line in text.splitlines())
    text = "\n".join(line for line in lines if line)
    return text[:MAX_TEXT_CHARS]


# ---------------------------------------------------------------- fetching

def _site(host: str | None) -> str:
    host = (host or "").lower()
    return host[4:] if host.startswith("www.") else host


class _SameHostRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects only within the same site (example.com <-> www.example.com)."""
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url), urlsplit(urljoin(req.full_url, newurl))
        if new.scheme != "https" or _site(new.hostname) != _site(old.hostname) or crawl_blocked(newurl):
            raise FetchError(f"refusing redirect from {req.full_url} to {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@dataclass
class Fetcher:
    """One instance per crawl run; tracks per-host pacing and robots rules."""
    opener: urllib.request.OpenerDirector = field(
        default_factory=lambda: urllib.request.build_opener(_SameHostRedirects()))
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    _last: dict[str, float] = field(default_factory=dict)
    _robots: dict[str, urllib.robotparser.RobotFileParser | None] = field(default_factory=dict)

    def _pace(self, host: str) -> None:
        wait = self._last.get(host, -1e9) + RATE_SECONDS - self.clock()
        if wait > 0:
            self.sleep(wait)
        self._last[host] = self.clock()

    def _raw_get(self, url: str, accept_types: tuple[str, ...]) -> tuple[int, str]:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            raise FetchError(f"{url}: only https URLs are fetched")
        if crawl_blocked(url):
            raise FetchError(f"{url}: host is on the crawl blocklist")
        self._pace(parts.hostname.lower())
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": ", ".join(accept_types)})
        try:
            with self.opener.open(request, timeout=TIMEOUT) as response:
                ctype = response.headers.get_content_type()
                if ctype not in accept_types:
                    raise FetchError(f"{url}: unexpected content type {ctype}")
                body = response.read(MAX_BYTES + 1)
                if len(body) > MAX_BYTES:
                    raise FetchError(f"{url}: response larger than {MAX_BYTES} bytes")
                charset = response.headers.get_content_charset() or "utf-8"
                return response.status, body.decode(charset, errors="replace")
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code, ""
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise FetchError(f"{url}: {exc}") from exc

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        host = parts.hostname.lower()
        if host not in self._robots:
            robots_url = f"https://{host}/robots.txt"
            try:
                status, body = self._raw_get(robots_url, ("text/plain",))
            except FetchError:
                status, body = 0, ""
            if status in (404, 410):
                parser = urllib.robotparser.RobotFileParser()
                parser.parse([])  # no robots.txt: everything allowed
            elif status == 200:
                parser = urllib.robotparser.RobotFileParser()
                parser.parse(body.splitlines())
            else:
                parser = None  # unreachable or forbidden: be conservative
            self._robots[host] = parser
        parser = self._robots[host]
        return parser is not None and parser.can_fetch(ROBOTS_TOKEN, url)

    def fetch_text(self, url: str) -> str:
        if crawl_blocked(url):
            raise FetchError(f"{url}: host is on the crawl blocklist")
        if not self.allowed(url):
            raise FetchError(f"{url}: disallowed by robots.txt (or robots.txt unreachable)")
        status, body = self._raw_get(url, ("text/html", "text/plain", "application/xhtml+xml"))
        if status != 200:
            raise FetchError(f"{url}: HTTP {status}")
        text = html_to_text(body, url)
        if is_bot_check(text):
            # Saving this would replace a good snapshot with a placeholder page.
            raise FetchError(f"{url}: got a bot-check page instead of the content")
        return text


# Interstitials that sites (or their CDN) show to automated visitors.
_BOT_CHECK = re.compile(
    r"request is being verified|checking (?:if the site connection is secure|your browser)|just a moment\.\.\."
    r"|verify (?:that )?you are (?:a )?human|enable javascript and cookies to continue|attention required",
    re.IGNORECASE)


def is_bot_check(text: str) -> bool:
    """Short pages whose text is a known challenge message."""
    return len(text) < 1500 and bool(_BOT_CHECK.search(text))


# ---------------------------------------------------------------- snapshots

def page_key(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:16]


def snapshot_path(source_id: str, url: str):
    return SNAPSHOTS_DIR / source_id / f"{page_key(url)}.txt"


def crawl(sources: dict[str, Source], fetcher: Fetcher, today: dt.date) -> dict:
    """Returns the change report; writes snapshots for pages that changed."""
    report = {"date": today.isoformat(), "changed": [], "unchanged": [], "errors": []}
    for source in sources.values():
        for url in source.pages:
            try:
                text = fetcher.fetch_text(url)
            except FetchError as exc:
                report["errors"].append({"source": source.id, "url": url, "error": str(exc)})
                continue
            if not text.strip():
                report["errors"].append({"source": source.id, "url": url, "error": "page has no text"})
                continue
            path = snapshot_path(source.id, url)
            previous = path.read_text("utf-8") if path.exists() else None
            entry = {"source": source.id, "mode": source.mode, "url": url}
            if previous == text:
                report["unchanged"].append(entry)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, "utf-8")
            report["changed"].append({**entry, "new": previous is None,
                                      "added": added_lines(previous or "", text)})
    return report


MAX_ADDED_LINES = 200


def added_lines(previous: str, current: str) -> list[str]:
    """Lines that are new on the page (for kidsport.status). Capped, since a
    redesigned page would otherwise list everything."""
    import difflib
    diff = difflib.unified_diff(previous.splitlines(), current.splitlines(), lineterm="", n=0)
    lines = [line[1:].strip()[:500] for line in diff
             if line.startswith("+") and not line.startswith("+++") and line[1:].strip()]
    return lines[:MAX_ADDED_LINES]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", action="append", help="only crawl these source ids")
    args = parser.parse_args(argv)
    sources = load_sources()
    if args.source:
        unknown = set(args.source) - sources.keys()
        if unknown:
            print(f"unknown source(s): {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
        sources = {k: v for k, v in sources.items() if k in args.source}

    report = crawl(sources, Fetcher(), dt.datetime.now(VANCOUVER).date())
    CANDIDATES_DIR.mkdir(exist_ok=True)
    (CANDIDATES_DIR / "changes.json").write_text(json.dumps(report, indent=2) + "\n", "utf-8")
    print(f"{len(report['changed'])} changed, {len(report['unchanged'])} unchanged, "
          f"{len(report['errors'])} error(s)")
    for error in report["errors"]:
        print(f"  ! {error['source']}: {error['error']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
