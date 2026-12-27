"""Semantic validation on top of the JSON Schema.

The schema checks shape; these rules check meaning and safety. A record that
breaks any rule is never published. Error messages name the record and field
so a reviewer can fix the data file directly.
"""
from __future__ import annotations

import datetime as dt
import re
import unicodedata
from typing import Any, Iterator

import json

from .paths import SPORTS_FILE
from .sources import Source

# Sports are data (data/sports.json), so adding one needs no code change here
# and no app update: clients read the list from the feed.
SPORTS = {s["id"] for s in json.loads(SPORTS_FILE.read_text("utf-8"))["sports"]}
STATUSES = {"open", "upcoming", "waitlist", "full", "closed", "unknown"}
LEVELS = {"beginner", "all", "competitive"}
PROVIDER_TYPES = {"club", "cityRec", "other"}
FORMATS = {"program", "camp", "dropIn"}
DAY_LENGTHS = {"full", "half", "mixed"}

# Scraped text is plain text only. Anything that looks like markup or a script
# URL is rejected rather than "cleaned", so a reviewer sees it.
_SUSPICIOUS = re.compile(r"<\s*/?\s*[a-z!]|javascript:|data:text|\{\{|\$\{", re.IGNORECASE)


def iter_strings(value: Any, path: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from iter_strings(item, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from iter_strings(item, f"{path}[{index}]")


def text_problems(text: str) -> list[str]:
    problems = []
    if any(unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs") for c in text):
        problems.append("contains control/invisible characters")
    if unicodedata.normalize("NFC", text) != text:
        problems.append("is not NFC-normalised")
    if _SUSPICIOUS.search(text):
        problems.append("looks like markup or a script")
    if text != text.strip():
        problems.append("has leading/trailing whitespace")
    return problems


def _date(value: str | None) -> dt.date | None:
    if value is None:
        return None
    return dt.date.fromisoformat(value)


def _minutes(value: str) -> int:
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def check_activity(record: dict, source: Source | None, city_ids: set[str], today: dt.date) -> list[str]:
    """Returns human-readable problems; empty means publishable."""
    errors: list[str] = []
    rid = record.get("id", "?")

    def err(message: str) -> None:
        errors.append(f"{rid}: {message}")

    if source is None:
        err(f"unknown _source '{record.get('_source')}'")
        return errors

    # Known vocabularies (clients tolerate unknown values; our data shouldn't have them).
    if record.get("sport") not in SPORTS:
        err(f"sport '{record.get('sport')}' is not in data/sports.json")
    if record.get("city") not in city_ids:
        err(f"city '{record.get('city')}' is not in data/cities.json")
    if "level" in record and record["level"] not in LEVELS:
        err(f"level '{record['level']}' is not one of {sorted(LEVELS)}")
    if record.get("provider", {}).get("type", "other") not in PROVIDER_TYPES:
        err(f"provider.type '{record['provider']['type']}' is unknown")
    fmt = record.get("format", "program")
    if fmt not in FORMATS:
        err(f"format '{fmt}' is not one of {sorted(FORMATS)}")
    camp = record.get("camp")
    if fmt == "camp" and camp is None:
        err("format camp needs a camp section with its weeks")
    if camp is not None and fmt != "camp":
        err("camp section is only allowed for format camp")
    if camp is not None:
        if camp.get("dayLength", "full") not in DAY_LENGTHS:
            err(f"camp.dayLength '{camp['dayLength']}' is not one of {sorted(DAY_LENGTHS)}")
        if "dailyStart" in camp and "dailyEnd" in camp and _minutes(camp["dailyEnd"]) <= _minutes(camp["dailyStart"]):
            err("camp.dailyEnd is not after dailyStart")
        previous_start = None
        for week in camp.get("weeks", []):
            try:
                start, end = _date(week["startDate"]), _date(week["endDate"])
            except ValueError as exc:
                err(f"invalid camp week date: {exc}")
                continue
            if end < start:
                err(f"camp week {week['startDate']} ends before it starts")
            if (end - start).days > 13:
                err(f"camp week {week['startDate']} is longer than two weeks; list each week separately")
            if previous_start and start < previous_start:
                err("camp weeks must be in date order")
            previous_start = start
            if week.get("status", "unknown") not in STATUSES:
                err(f"camp week {week['startDate']} status '{week['status']}' is unknown")
    status = record.get("registration", {}).get("status", "unknown")
    if status not in STATUSES:
        err(f"registration.status '{status}' is unknown")
    # Listing-only records carry just the basics plus the official site; anything
    # more would be detail we haven't verified, and they're never monitored.
    if record.get("listingOnly"):
        if not record.get("provider", {}).get("website"):
            err("listingOnly needs provider.website")
        if status != "unknown" or "opensOn" in record.get("registration", {}):
            err("listingOnly records keep registration status unknown")
        if fmt != "program" or "price" in record or record.get("schedule", {}).get("sessions"):
            err("listingOnly records are programs without price or sessions")

    # Links: only the source's own official domains (anti-phishing).
    for field, url in (("provider.website", record.get("provider", {}).get("website")),
                       ("registration.url", record.get("registration", {}).get("url"))):
        if url is not None and not source.link_allowed(url):
            err(f"{field} {url} is not on {source.id}'s linkDomains")
    if (url := record.get("sourceURL")) is not None and not source.reference_allowed(url):
        err(f"sourceURL {url} is not on {source.id}'s allowed domains")

    # Plain, clean text everywhere.
    for path, text in iter_strings({k: v for k, v in record.items() if not k.startswith("_")}):
        for problem in text_problems(text):
            err(f"{path} {problem}")

    # A translation must have an English original to fall back to.
    for language, texts in (record.get("localized") or {}).items():
        for path in texts:
            section, _, key = path.partition(".")
            if (record.get(section) or {}).get(key) is None:
                err(f"localized.{language}.{path} has no base value to translate")

    # Ages and birth years must be plausible for youth sport.
    e = record.get("eligibility", {})
    if "minAge" in e and "maxAge" in e and e["minAge"] > e["maxAge"]:
        err("eligibility.minAge is greater than maxAge")
    years = list(e.get("birthYears", []))
    for division in e.get("divisionDetails", []):
        years += division.get("birthYears", [])
    for year in years:
        if not (today.year - 25 <= year <= today.year):
            err(f"birth year {year} is implausible")

    # Dates and times must be real and ordered.
    try:
        s = record.get("schedule", {})
        start, end = _date(s.get("startDate")), _date(s.get("endDate"))
        if start and end and end < start:
            err("schedule.endDate is before startDate")
        for key in ("lastVerified",):
            if (d := _date(record.get(key))) and d > today:
                err(f"{key} is in the future")
        _date(record.get("registration", {}).get("opensOn"))
        for session in s.get("sessions", []):
            if _minutes(session["end"]) <= _minutes(session["start"]):
                err(f"session {session} ends before it starts")
    except ValueError as exc:
        err(f"invalid date: {exc}")

    return errors
