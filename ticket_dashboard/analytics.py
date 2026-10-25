"""Validate synthetic support records and calculate reproducible metrics."""

import csv
import io
import json
from collections import Counter
from datetime import datetime, timezone

MAX_BYTES = 1_000_000
COLUMNS = ["ticket_id", "created_at", "closed_at", "category", "priority", "status", "team"]
STATUSES = {"open", "pending", "resolved"}
PRIORITIES = {"low", "medium", "high", "urgent"}


def timestamp(value):
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None:
            raise ValueError("timestamp requires a timezone")
        return result.astimezone(timezone.utc)
    except (ValueError, AttributeError) as exc:
        raise ValueError("timestamps must be ISO 8601 with a timezone") from exc


def analyze(raw):
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("CSV must contain 1 to 1,000,000 bytes")
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    except UnicodeDecodeError as exc:
        raise ValueError("CSV must use UTF-8") from exc
    if reader.fieldnames != COLUMNS:
        raise ValueError("CSV columns must be: " + ",".join(COLUMNS))
    records, ids = [], set()
    for number, row in enumerate(reader, 2):
        if None in row or any(value is None for value in row.values()):
            raise ValueError(f"row {number}: wrong column count")
        row = {key: value.strip() for key, value in row.items()}
        if any(len(value) > 160 or any(ord(ch) < 32 for ch in value) for value in row.values()):
            raise ValueError(f"row {number}: field too long or contains control characters")
        if not all(row[key] for key in COLUMNS if key != "closed_at"):
            raise ValueError(f"row {number}: required field missing")
        if row["ticket_id"] in ids:
            raise ValueError(f"row {number}: duplicate ticket_id")
        if row["status"] not in STATUSES or row["priority"] not in PRIORITIES:
            raise ValueError(f"row {number}: invalid status or priority")
        created = timestamp(row["created_at"])
        closed = timestamp(row["closed_at"]) if row["closed_at"] else None
        if (row["status"] == "resolved") != (closed is not None):
            raise ValueError(f"row {number}: only resolved tickets require closed_at")
        if closed is not None and closed < created:
            raise ValueError(f"row {number}: closed_at precedes created_at")
        row["resolution_hours"] = round((closed - created).total_seconds() / 3600, 3) if closed else None
        row["created_at"] = created.isoformat()
        row["closed_at"] = closed.isoformat() if closed else ""
        records.append(row)
        ids.add(row["ticket_id"])
        if len(records) > 5000:
            raise ValueError("CSV exceeds 5,000 tickets")
    if not records:
        raise ValueError("CSV must contain at least one ticket")
    records.sort(key=lambda record: record["ticket_id"])
    resolutions = [row["resolution_hours"] for row in records if row["resolution_hours"] is not None]
    return {
        "schema_version": 1,
        "summary": {
            "total": len(records),
            "unresolved": sum(row["status"] != "resolved" for row in records),
            "resolved": len(resolutions),
            "average_resolution_hours": round(sum(resolutions) / len(resolutions), 3) if resolutions else None,
        },
        "by_category": dict(sorted(Counter(row["category"] for row in records).items())),
        "by_team": dict(sorted(Counter(row["team"] for row in records).items())),
        "tickets": records,
    }


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")


def decode_object(raw):
    if len(raw) > 3_000_000:
        raise ValueError("JSON artifact exceeds 3 MB")
    def reject_constant(value):
        raise ValueError("non-finite JSON number")
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result
    try:
        value = json.loads(raw.decode("utf-8"), parse_constant=reject_constant, object_pairs_hook=unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("artifact must be valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("artifact must be a JSON object")
    return value


def validate_analysis(raw, expected):
    result = decode_object(raw)
    # Compare canonical JSON as well: Python treats True == 1 and must not admit it.
    if json.dumps(result, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError("analysis artifact does not match independently calculated CSV facts")
    return result


def validate_spec(raw):
    result = decode_object(raw)
    if set(result) != {"schema_version", "title", "charts", "table"}:
        raise ValueError("dashboard spec requires schema_version, title, charts, table only")
    if type(result["schema_version"]) is not int or result["schema_version"] != 1:
        raise ValueError("unsupported dashboard schema")
    title = result["title"]
    if not isinstance(title, str) or not 1 <= len(title) <= 100 or any(ord(ch) < 32 for ch in title):
        raise ValueError("dashboard title must contain 1 to 100 printable characters")
    if result["charts"] != ["category", "team"] or result["table"] is not True:
        raise ValueError("dashboard must include category/team charts and ticket table")
    return result
