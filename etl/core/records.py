"""Small parsing, lineage, duplicate and output helpers for source ETL."""
import csv
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile


def parse_date(value, formats):
    value = value.strip()
    for pattern, fmt in formats:
        if re.fullmatch(pattern, value):
            try:
                return datetime.strptime(value, fmt).date(), None
            except ValueError:
                break
    return None, "invalid" if value else "missing"


def within_window(day, window):
    return day is not None and window[0] <= day <= window[1]


def positive_decimal(value):
    value = value.strip()
    if not value:
        return None, "missing"
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        return None, "invalid"
    if not parsed.is_finite():
        return None, "nonfinite"
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value):
        return None, "invalid"
    if parsed <= 0:
        return None, "nonpositive"
    return parsed, None


def lineage(dataset_id, fingerprint, source_row_number):
    identity = f"{dataset_id}:{fingerprint}:{source_row_number}"
    return dict(record_id=hashlib.sha256(identity.encode()).hexdigest(), dataset_id=dataset_id,
                source_fingerprint=fingerprint, source_row_number=source_row_number)


def duplicate_groups(rows, key, signature):
    """Return exact repeat indices and candidate groups sharing a complete business key."""
    seen, repeats, groups = set(), set(), {}
    for i, row in enumerate(rows):
        sig = signature(row)
        if sig in seen:
            repeats.add(i)
        seen.add(sig)
        candidate = key(row)
        if candidate and all(candidate):
            groups.setdefault(candidate, []).append(i)
    return repeats, {k: group for k, group in groups.items() if len(group) > 1}


def reconcile(expected, dispositions):
    if expected != sum(dispositions.values()):
        raise ValueError(f"Record reconciliation failed: {expected} != {dict(dispositions)}")


def atomic_output(path, render):
    """Render to a sibling temporary file and atomically replace the target."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                                delete=False) as stream:
            temporary = Path(stream.name)
            render(stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_csv(path, fields, rows):
    def render(stream):
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    atomic_output(path, render)


def write_json(path, data):
    atomic_output(path, lambda stream: json.dump(data, stream, indent=2, allow_nan=False))
