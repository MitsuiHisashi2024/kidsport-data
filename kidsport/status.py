"""Free, rule-based registration status updates (no AI, no API key).

    python -m kidsport.status

Runs after kidsport.crawl and kidsport.extract. For each changed page that the
AI step didn't handle, it looks only at the lines that are *new* on the page
and matches well-known phrases ("registration is now open", "waitlist",
"sold out", ...). A record's status is changed only when it is safe:

  * the page belongs to exactly one record (its sourceURL or registration.url),
  * the new lines point to exactly one status, and
  * that status differs from the record's current one.

Everything else becomes a hint in the PR description. Every changed page that
still needs a person (because other text may have changed too) is appended to
data/review-queue.json, so merging the PR never loses work: the queue is worked
through on the next manual "更新数据" pass and then cleared.

Page text is untrusted: it only selects one of the fixed status values and is
quoted (neutralised) in the PR description; it is never copied into records.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from .paths import ACTIVITIES_DIR, CANDIDATES_DIR, REVIEW_FILE

VANCOUVER = ZoneInfo("America/Vancouver")

# Checked in this order; a line may match several (that counts as a conflict).
_PATTERNS: list[tuple[str, re.Pattern]] = [(status, re.compile(rx, re.IGNORECASE)) for status, rx in [
    ("upcoming", r"\bregistration\b[^.!?]{0,60}\b(?:opens|will open|opening soon)\b|\b(?:not yet open|coming soon)\b"),
    ("closed", r"\bregistration\b[^.!?]{0,40}\b(?:is |has |now )*(?:closed|ended)\b"),
    ("full", r"\b(?:sold out|fully booked|no (?:spots|spaces) (?:left|available)"
             r"|(?:is|are) (?:now |currently )?full\b(?![- ](?:day|time|price|refund))"
             r"|(?:program|class|session|camp|team|division)s? (?:now )?full)\b"),
    ("waitlist", r"\bwait[- ]?list(?:ed)?\b"),
    ("open", r"\bregistration\b[^.!?]{0,60}\b(?:is )?(?:now )?open\b(?!s|ing)|\bnow accepting registrations?\b"),
]]


# "All lift tickets are sold out until 5:30pm" is about the venue, not the program.
_NOT_THE_PROGRAM = re.compile(r"\b(?:lift |day )?tickets?\b|\bpass(?:es)?\b|\bparking\b|\brentals?\b|\bmerch",
                              re.IGNORECASE)


def classify(line: str) -> set[str]:
    found = {status for status, pattern in _PATTERNS if pattern.search(line)}
    # "Registration opens Jan 1" also reads as "registration ... open"; the future wins.
    if "upcoming" in found:
        found.discard("open")
    if "full" in found and _NOT_THE_PROGRAM.search(line):
        found.discard("full")
    return found


def detect(lines: list[str]) -> tuple[set[str], list[str]]:
    """All statuses the new lines point to, plus the lines that said so."""
    statuses: set[str] = set()
    evidence: list[str] = []
    for line in lines:
        if found := classify(line):
            statuses |= found
            evidence.append(line)
    return statuses, evidence


@dataclass
class Plan:
    updates: list[dict] = field(default_factory=list)   # {"path", "id", "from", "to", "evidence"}
    hints: list[dict] = field(default_factory=list)     # {"source", "url", "message", "evidence"}
    review: list[dict] = field(default_factory=list)    # review-queue entries


def _norm(url: str | None) -> str:
    return (url or "").split("#")[0].rstrip("/").lower()


def plan(changes: list[dict], records: list[tuple[Path, dict]], today: dt.date) -> Plan:
    result = Plan()
    for change in changes:
        url, source = change["url"], change["source"]
        if change.get("new"):
            continue  # first snapshot of a page: it's the baseline, nothing changed yet
        result.review.append({"date": today.isoformat(), "source": source, "url": url})
        statuses, evidence = detect(change.get("added", []))
        if not statuses:
            continue
        matches = [(p, r) for p, r in records if r.get("_source") == source
                   and _norm(url) in {_norm(r.get("sourceURL")), _norm(r.get("registration", {}).get("url"))}]
        if len(statuses) > 1:
            result.hints.append({"source": source, "url": url, "evidence": evidence,
                                 "message": "mixed signals: " + ", ".join(sorted(statuses))})
            continue
        status = next(iter(statuses))
        if len(matches) != 1:
            result.hints.append({"source": source, "url": url, "evidence": evidence,
                                 "message": f"looks like `{status}`, but the page covers {len(matches)} records"})
            continue
        path, record = matches[0]
        current = record.get("registration", {}).get("status", "unknown")
        if current != status:
            result.updates.append({"path": path, "id": record["id"], "from": current, "to": status,
                                   "evidence": evidence})
    return result


def apply_updates(updates: list[dict], today: dt.date) -> None:
    for update in updates:
        path: Path = update["path"]
        record = json.loads(path.read_text("utf-8"))
        record.setdefault("registration", {})["status"] = update["to"]
        if update["to"] != "upcoming":
            record["registration"].pop("opensOn", None)  # an old opening date no longer applies
        record["lastVerified"] = today.isoformat()
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", "utf-8")


def merge_review(existing: list[dict], new: list[dict]) -> list[dict]:
    """Keeps the first date a page was queued; one entry per page."""
    seen = {e["url"] for e in existing}
    return existing + [e for e in new if e["url"] not in seen and not seen.add(e["url"])]


def _quote(text: str) -> str:
    return "`" + text.replace("`", "'").replace("\n", " ")[:200] + "`"


def summary(result: Plan) -> str:
    lines = ["", "### Automatic status updates (keyword rules)"]
    if not result.updates and not result.hints:
        lines.append("- none")
    for u in result.updates:
        lines.append(f"- `{u['id']}`: **{u['from']} → {u['to']}** — page says {_quote(u['evidence'][0])}")
    for h in result.hints:
        lines.append(f"- ⚠️ not changed ({h['message']}): {h['url']} — {_quote(h['evidence'][0])}")
    if result.updates:
        lines.append("")
        lines.append("Notes and translations of updated records are reviewed in the next manual pass.")
    if result.review:
        lines += ["", f"{len(result.review)} changed page(s) added to `data/review-queue.json` for the next "
                  "manual pass, so this PR is safe to merge now."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    changes_file = CANDIDATES_DIR / "changes.json"
    if not changes_file.exists():
        print("run `python -m kidsport.crawl` first", file=sys.stderr)
        return 2
    report = json.loads(changes_file.read_text("utf-8"))
    ai_handles_auto = os.environ.get("KIDSPORT_AI_EXTRACTION") == "true"
    changes = [c for c in report["changed"] if not (ai_handles_auto and c["mode"] == "auto")]
    today = dt.datetime.now(VANCOUVER).date()
    records = [(p, json.loads(p.read_text("utf-8"))) for p in sorted(ACTIVITIES_DIR.glob("*.json"))]

    result = plan(changes, records, today)
    apply_updates(result.updates, today)
    if result.review:
        existing = json.loads(REVIEW_FILE.read_text("utf-8"))["pages"] if REVIEW_FILE.exists() else []
        REVIEW_FILE.write_text(json.dumps({"pages": merge_review(existing, result.review)},
                                          ensure_ascii=False, indent=2) + "\n", "utf-8")
    summary_file = CANDIDATES_DIR / "summary.md"
    previous = summary_file.read_text("utf-8") if summary_file.exists() else ""
    summary_file.write_text(previous + summary(result), "utf-8")
    print(f"{len(result.updates)} status update(s), {len(result.hints)} hint(s), "
          f"{len(result.review)} page(s) queued for review")
    return 0


if __name__ == "__main__":
    sys.exit(main())
