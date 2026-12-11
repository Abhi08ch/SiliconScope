"""Streaming publication and lineage shared by the archive adapters."""
from contextlib import ExitStack, contextmanager
import csv
from datetime import date
import json
import os
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from .records import lineage, parse_date, positive_decimal

if __package__ == "etl.core":
    from ..validate_registry import fingerprint, load_registry
else:
    from validate_registry import fingerprint, load_registry

ISO = [(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", "%Y-%m-%d")]
COMMON = "record_id dataset_id source_fingerprint archive_member source_row_number nested_position observation_date in_analytical_window headline_eligible disposition quality_flags".split()


def registry_source(root, dataset):
    registry = root / "config/dataset_registry.json"
    entry, = [e for e in load_registry(registry) if e["dataset_id"] == dataset]
    window = tuple(map(date.fromisoformat, json.loads(registry.read_text())["analytical_window"]))
    path = root / entry["relative_file_path"]
    return entry, window, path, fingerprint(path)


@contextmanager
def members(path):
    with ZipFile(path) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Duplicate archive member names make lineage ambiguous")
        yield archive, names


def archive_lineage(dataset, digest, member, position, nested=""):
    identity = json.dumps([member, position, nested], separators=(",", ":"))
    return dict(lineage(dataset, digest, identity), archive_member=member,
                source_row_number=position, nested_position=nested)


def parsed_date(raw):
    day, error = parse_date(as_text(raw), ISO)
    return day if not error else None


def as_text(value):
    return "" if value is None else str(value)


def positive(value):
    return positive_decimal(as_text(value))


@contextmanager
def staged_csvs(root, specs):
    """Render and sync every CSV before replacing any target. Publish each file atomically."""
    temporary = {}
    try:
        with ExitStack() as stack:
            writers = {}
            for key, (relative, columns) in specs.items():
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                stream = stack.enter_context(NamedTemporaryFile(mode="w", encoding="utf-8", newline="",
                                                                dir=target.parent, delete=False))
                temporary[stream.name] = target
                writer = csv.DictWriter(stream, fieldnames=columns)
                writer.writeheader()
                writers[key] = (writer, stream)
            yield {key: writer for key, (writer, _) in writers.items()}
            for _, stream in writers.values():
                stream.flush()
                os.fsync(stream.fileno())
        for staged, target in temporary.items():
            os.replace(staged, target)
    finally:
        for staged in temporary:
            from pathlib import Path
            Path(staged).unlink(missing_ok=True)


def output_hashes(root, specs):
    return {key: dict(path=relative, sha256=fingerprint(root / relative))
            for key, (relative, _) in specs.items()}
