"""Assemble, validate and (optionally) sign the feed.

    python -m kidsport.build [--previous-manifest PATH] [--sign]

Outputs in dist/v1/:
    activities.json         unsigned feed (for inspection; not served to apps)
    activities.signed.json  signed envelope (what apps download)
    manifest.json           sequence + per-source counts (used by the next build's anomaly check)

Signing reads the key from env KIDSPORT_SIGNING_KEY (base64 Ed25519 seed) and
KIDSPORT_KEY_ID. The key only exists in the GitHub "production" environment.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

import jsonschema

from . import rules, signing
from .paths import ACTIVITIES_DIR, BREAKS_FILE, CITIES_FILE, DIST_DIR, META_FILE, SCHEMA, SPORTS_FILE
from .sources import Source, load_sources

VANCOUVER = ZoneInfo("America/Vancouver")
# A source that loses more than this share of its programs in one build is held
# back: that usually means a site redesign broke extraction, not real closures.
MAX_DROP = 0.30
# Records not re-checked for this long are flagged (not blocked) for review.
STALE_DAYS = 90


class BuildError(Exception):
    def __init__(self, problems: list[str]):
        super().__init__(f"{len(problems)} problem(s)")
        self.problems = problems


def load_records() -> list[tuple[Path, dict]]:
    return [(p, json.loads(p.read_text("utf-8"))) for p in sorted(ACTIVITIES_DIR.glob("*.json"))]


def anomaly_problems(counts: Counter, previous: dict | None) -> list[str]:
    if not previous:
        return []
    problems = []
    for source_id, before in previous.get("counts", {}).items():
        after = counts.get(source_id, 0)
        if before >= 3 and after < before * (1 - MAX_DROP):
            problems.append(f"{source_id}: programs dropped from {before} to {after} "
                            f"(>{int(MAX_DROP * 100)}%). Confirm with --allow-drop {source_id}")
    return problems


def freshness_warnings(records: list[tuple[Path, dict]], today: dt.date) -> list[str]:
    """Non-blocking reminders: data that is probably out of date."""
    warnings = []
    for _, record in records:
        rid = record.get("id", "?")
        verified = record.get("lastVerified")
        if verified is None:
            warnings.append(f"{rid}: never verified (no lastVerified)")
        elif (today - dt.date.fromisoformat(verified)).days > STALE_DAYS:
            warnings.append(f"{rid}: last verified {verified}, over {STALE_DAYS} days ago")
        end = (record.get("schedule") or {}).get("endDate")
        weeks = (record.get("camp") or {}).get("weeks") or []
        if weeks:
            end = max(w["endDate"] for w in weeks)
        if end and dt.date.fromisoformat(end) < today:
            warnings.append(f"{rid}: season ended {end} (apps hide it; update or remove the record)")
    return warnings


def build_feed(today: dt.date, previous: dict | None = None, allow_drop: frozenset[str] = frozenset(),
               sources: dict[str, Source] | None = None, records: list[tuple[Path, dict]] | None = None,
               now: float | None = None) -> tuple[dict, dict]:
    sources = load_sources() if sources is None else sources
    records = load_records() if records is None else records
    cities = json.loads(CITIES_FILE.read_text("utf-8"))["cities"]
    all_sports = json.loads(SPORTS_FILE.read_text("utf-8"))["sports"]
    meta = json.loads(META_FILE.read_text("utf-8"))
    city_ids = {c["id"] for c in cities}
    districts = json.loads(BREAKS_FILE.read_text("utf-8"))["districts"] if BREAKS_FILE.exists() else []
    district_ids = {d["id"] for d in districts}

    problems: list[str] = []
    activities, counts, seen = [], Counter(), set()
    for path, record in records:
        rid = record.get("id")
        if rid != path.stem:
            problems.append(f"{path.name}: id '{rid}' must match the file name")
        if rid in seen:
            problems.append(f"{rid}: duplicate id")
        seen.add(rid)
        source = sources.get(record.get("_source", ""))
        problems += rules.check_activity(record, source, city_ids, today)
        counts[record.get("_source", "?")] += 1
        # Internal fields (prefixed "_") never leave the repo.
        activities.append({k: v for k, v in record.items() if not k.startswith("_")})

    for city in cities:
        for neighbor in city.get("neighbors", []):
            if neighbor not in city_ids or neighbor == city["id"]:
                problems.append(f"city {city['id']}: neighbor '{neighbor}' is not another known city")
        if "schoolDistrict" in city and city["schoolDistrict"] not in district_ids:
            problems.append(f"city {city['id']}: school district '{city['schoolDistrict']}' is not in {BREAKS_FILE.name}")
    breaks = [{"district": d["id"], "districtName": d["name"], **b} for d in districts for b in d["breaks"]
              if dt.date.fromisoformat(b["endDate"]) >= today]  # past holidays are no use to apps
    for b in breaks:
        if b["endDate"] < b["startDate"]:
            problems.append(f"school break {b['district']} {b['kind']}: ends before it starts")

    problems += [p for p in anomaly_problems(counts, previous) if p.split(":")[0] not in allow_drop]

    previous_sequence = (previous or {}).get("sequence", 0)
    sequence = max(previous_sequence + 1, int(now if now is not None else time.time()))
    feed = {
        "schemaVersion": 1,
        "sequence": sequence,
        "generatedOn": today.isoformat(),
        **{k: meta[k] for k in ("region", "disclaimer") if k in meta},
        "cities": cities,
        # Only sports with programs, so apps never offer an empty choice.
        "sports": [s for s in all_sports if any(a.get("sport") == s["id"] for a in activities)],
        "schoolBreaks": breaks,
        "activities": sorted(activities, key=lambda a: a["id"]),
    }
    validator = jsonschema.Draft202012Validator(json.loads(SCHEMA.read_text("utf-8")))
    for error in validator.iter_errors(feed):
        location = "/".join(str(p) for p in error.absolute_path)
        problems.append(f"schema: {location}: {error.message}")

    if problems:
        raise BuildError(problems)
    manifest = {"sequence": sequence, "generatedOn": feed["generatedOn"], "counts": dict(sorted(counts.items()))}
    return feed, manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--previous-manifest", type=Path, help="manifest.json of the currently published feed")
    parser.add_argument("--allow-drop", action="append", default=[], help="source id allowed to shrink a lot")
    parser.add_argument("--sign", action="store_true", help="write the signed envelope")
    args = parser.parse_args(argv)

    previous = None
    if args.previous_manifest and args.previous_manifest.exists():
        previous = json.loads(args.previous_manifest.read_text("utf-8"))
    today = dt.datetime.now(VANCOUVER).date()
    try:
        feed, manifest = build_feed(today, previous, frozenset(args.allow_drop))
    except BuildError as exc:
        print(f"Build failed with {len(exc.problems)} problem(s):", file=sys.stderr)
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1

    for warning in freshness_warnings(load_records(), today):
        print(f"  ⚠ {warning}")

    out = DIST_DIR / "v1"
    out.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(feed, ensure_ascii=False, indent=1) + "\n").encode()
    (out / "activities.json").write_bytes(payload)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", "utf-8")
    if args.sign:
        key_b64, key_id = os.environ.get("KIDSPORT_SIGNING_KEY"), os.environ.get("KIDSPORT_KEY_ID")
        if not key_b64 or not key_id:
            print("KIDSPORT_SIGNING_KEY and KIDSPORT_KEY_ID must be set to sign. An empty secret usually "
                  "means `keygen.py` refused to run (e.g. the key id already existed) while its output was "
                  "piped into `gh secret set`. Generate a new key id.", file=sys.stderr)
            return 1
        envelope = signing.sign(payload, signing.private_key_from_b64(key_b64), key_id)
        (out / "activities.signed.json").write_bytes(envelope)
    print(f"Built feed sequence {manifest['sequence']}: {len(feed['activities'])} activities "
          f"from {len(manifest['counts'])} sources{' (signed)' if args.sign else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
