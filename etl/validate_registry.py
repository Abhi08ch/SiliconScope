"""Validate the registry and inspect source structures without profiling observations."""
from datetime import date

import csv
import fnmatch
import hashlib
import json
import re
import zipfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT = """dataset_id dataset_name relative_file_path source_name source_url license
redistribution_status file_format market currency dataset_role observation_granularity
price_type processing_status""".split()
LISTS = """hardware_categories date_fields price_fields candidate_business_keys
analytical_eligibility_rules known_limitations""".split()


def fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def strings(value):
    return isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)


def metadata_errors(entry):
    errors = [k for k in TEXT if not isinstance(entry.get(k), str) or not entry[k].strip()]
    errors.extend(k for k in LISTS if not strings(entry.get(k)))
    for key in ("hardware_categories", "analytical_eligibility_rules", "known_limitations"):
        if key not in errors and not entry[key]:
            errors.append(key)
    fmt = entry.get("file_format")
    structure = entry.get("expected_structure")
    if fmt not in ("csv", "json", "zip"):
        errors.append("file_format")
    elif entry.get("processing_status") == "awaiting file" and structure == "unverified":
        pass
    elif fmt == "csv" and strings(entry.get("expected_columns")) and entry["expected_columns"]:
        pass
    elif not isinstance(structure, dict):
        errors.append("expected_structure")
    elif fmt == "csv":
        if structure.get("kind") != "dated_headerless_csv" or not strings(structure.get("marker_labels")) or not structure["marker_labels"]:
            errors.append("dated CSV structure")
    elif fmt == "zip":
        if not strings(structure.get("required_members")) or not structure["required_members"]:
            errors.append("required archive members")
    elif structure.get("kind") not in ("object", "array"):
        errors.append("JSON root kind")
    if "comment_prefix" in entry and not isinstance(entry["comment_prefix"], str):
        errors.append("comment_prefix")
    if isinstance(structure, dict):
        for key in ("required_keys", "segment_record_fields", "sample_record_fields"):
            if key in structure and not strings(structure[key]):
                errors.append(key)
        if "snapshot_pattern" in structure and not isinstance(structure["snapshot_pattern"], str):
            errors.append("snapshot_pattern")
        if "segment_record_fields" in structure and structure.get("kind") != "object":
            errors.append("segment records require an object")
    if entry.get("dataset_id") and not re.fullmatch(r"[a-z0-9_]+", str(entry["dataset_id"])):
        errors.append("dataset_id syntax")
    return errors


def inspect_structure(path, entry):
    fmt = entry["file_format"]
    spec = entry.get("expected_structure", {})
    if spec == "unverified":
        raise ValueError("File now present. Inspect its schema and replace the provisional metadata.")
    if fmt == "csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            prefix = entry.get("comment_prefix")
            lines = (line for line in stream if not line.startswith(prefix)) if prefix else stream
            first = next(csv.reader(lines), None)
        if "expected_columns" in entry:
            if first != entry["expected_columns"]:
                raise ValueError("CSV header mismatch")
        elif not first or not re.fullmatch(r"\d{8}", first[0]) or first[1:] != spec["marker_labels"]:
            raise ValueError("Invalid initial dated header")
    elif fmt == "json":
        with path.open(encoding="utf-8-sig") as stream:
            value = json.load(stream)
        expected = dict if spec["kind"] == "object" else list
        if not isinstance(value, expected):
            raise ValueError("JSON root type mismatch")
        if expected is dict and not set(spec.get("required_keys", [])).issubset(value):
            raise ValueError("Missing JSON keys")
        if "segment_record_fields" in spec:
            records = value.get("records")
            if not isinstance(records, dict) or not records:
                raise ValueError("Expected segment records")
            for segment, record in records.items():
                if not isinstance(record, dict) or set(spec["segment_record_fields"]).difference(record):
                    raise ValueError(f"Missing segment fields for {segment}")
    else:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            names = archive.namelist()
            if set(spec["required_members"]).difference(names):
                raise ValueError("Missing required archive members")
            pattern = spec.get("snapshot_pattern")
            snapshots = fnmatch.filter(names, pattern) if pattern else []
            if pattern and not snapshots:
                raise ValueError("Missing dated snapshots")
            if snapshots and spec.get("sample_record_fields"):
                # Read only the first object in one array, within a bounded prefix.
                with archive.open(snapshots[0]) as stream:
                    prefix = stream.read(65536).decode("utf-8-sig", errors="replace").lstrip()
                if not prefix.startswith("["):
                    raise ValueError("Expected an array in sampled snapshot")
                record, _ = json.JSONDecoder().raw_decode(prefix[1:].lstrip())
                if not isinstance(record, dict) or set(spec["sample_record_fields"]).difference(record):
                    raise ValueError("Unexpected sampled snapshot fields")
            return {"member_count": len(members), "files": sum(not m.is_dir() for m in members),
                    "dated_snapshots": len(snapshots), "required_members": spec["required_members"]}
    return None


def load_registry(path):
    registry = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(registry, dict) or not isinstance(registry.get("datasets"), list) or not registry["datasets"]:
        raise ValueError("Expected a nonempty datasets list")
    window = registry.get("analytical_window")
    if not strings(window) or len(window) != 2 or not all(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", d) for d in window):
        raise ValueError("Invalid analytical_window: expected two ISO dates")
    if date.fromisoformat(window[0]) > date.fromisoformat(window[1]):
        raise ValueError("Reversed analytical_window")
    return registry["datasets"]


def validate(root):
    raw = (root / "data/raw").resolve()
    discovered = {p.relative_to(root).as_posix() for p in raw.rglob("*") if p.is_file()}
    report = {"total_registered_datasets": 0, "total_discovered_raw_files": len(discovered),
              "missing_files": [], "unregistered_files": [], "files": [], "archive_summaries": {},
              "validation_errors": [], "metadata_warnings": [], "distributions": {}}
    errors = report["validation_errors"]
    try:
        entries = load_registry(root / "config/dataset_registry.json")
    except (OSError, ValueError) as exc:
        errors.append(str(exc))
        entries = []
    report["total_registered_datasets"] = len(entries)
    ids, paths = set(), set()
    counters = {k: Counter() for k in ("dataset_role", "hardware_categories", "file_format",
                                        "market", "currency", "license", "redistribution_status")}
    for number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            errors.append(f"Entry {number} must be an object")
            continue
        issues = metadata_errors(entry)
        label = entry.get("dataset_id", f"entry {number}")
        if issues:
            errors.append(f"{label}: invalid or missing {', '.join(issues)}")
        if isinstance(label, str):
            if label in ids:
                errors.append(f"Duplicate dataset ID: {label}")
            ids.add(label)
        uncertain = [key for key in ("source_name", "source_url", "license", "redistribution_status")
                     if entry.get(key) in ("unknown", "unverified")]
        if uncertain:
            report["metadata_warnings"].append({"dataset_id": label, "unverified_fields": uncertain})
        for field, counts in counters.items():
            value = entry.get(field)
            if isinstance(value, str):
                counts[value] += 1
            elif isinstance(value, list) and strings(value):
                counts.update(value)
        relative = entry.get("relative_file_path")
        if not isinstance(relative, str) or Path(relative).is_absolute():
            errors.append(f"{label}: expected relative raw path")
            continue
        try:
            path = (root / relative).resolve()
        except (OSError, ValueError) as exc:
            errors.append(f"{label}: invalid path: {exc}")
            continue
        if not path.is_relative_to(raw) or path == raw:
            errors.append(f"{label}: path outside data/raw")
            continue
        if path in paths:
            errors.append(f"Duplicate registered path: {relative}")
        paths.add(path)
        if path.suffix.lower()[1:] != entry.get("file_format"):
            errors.append(f"{label}: file extension mismatch")
        if not path.is_file():
            report["missing_files"].append(relative)
            errors.append(f"{label}: missing {relative}")
            continue
        try:
            report["files"].append({"dataset_id": label, "path": relative, "role": entry.get("dataset_role"),
                                    "size_bytes": path.stat().st_size, "sha256": fingerprint(path)})
            if not issues:
                summary = inspect_structure(path, entry)
                if summary:
                    report["archive_summaries"][label] = summary
        except (OSError, ValueError, TypeError, csv.Error, zipfile.BadZipFile, RuntimeError) as exc:
            errors.append(f"{label}: {exc}")
    report["unregistered_files"] = sorted(p for p in discovered if (root / p).resolve() not in paths)
    errors.extend(f"Unregistered: {p}" for p in report["unregistered_files"])
    report["distributions"] = counters
    return report


def main():
    report = validate(ROOT)
    output = ROOT / "reports/dataset_inventory.json"
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Registered {report['total_registered_datasets']}, discovered {report['total_discovered_raw_files']}, "
          f"errors {len(report['validation_errors'])}, metadata warnings {len(report['metadata_warnings'])}.")
    for error in report["validation_errors"]:
        print(error)
    print(output)
    return int(bool(report["validation_errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
