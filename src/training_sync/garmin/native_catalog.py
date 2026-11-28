"""Validated, operation-scoped cache for Garmin's public exercise catalog."""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import requests

from training_sync.domain.exercise_catalog import normalize_exercise_identity

logger = logging.getLogger(__name__)
SCHEMA_VERSION = 1
MAX_AGE = timedelta(days=7)
# A greater than 25% shrink is treated as likely truncation, not catalog churn.
MAX_SHRINK_FRACTION = 0.25
MIN_LABEL_COVERAGE = 0.90
CATEGORY_ONLY_ALIASES = frozenset({
    "HIP RAISE", "RUN", "LEG CURL", "DEADLIFT", "CARRY", "CHOP", "CORE",
    "ELLIPTICAL", "HYPEREXTENSION", "SHRUG", "TIRE", "BATTLE ROPE",
    "BENCH PRESS", "CALF RAISE", "FLOOR CLIMB", "HIP STABILITY", "HIP SWING",
    "LEG RAISE", "SHOULDER STABILITY", "SLEDGE HAMMER", "STAIR STEPPER",
})
EXERCISES_URL = "https://connect.garmin.com/web-data/exercises/Exercises.json"
TRANSLATIONS_URL = "https://connect.garmin.com/web-translations/exercise_types/exercise_types.properties"
_QUALIFIED_IDENTITY = re.compile(
    r"^(_?[A-Z0-9]+(?:_[A-Z0-9]+)*)/(_?[A-Z0-9]+(?:_[A-Z0-9]+)*)$",
    re.IGNORECASE,
)


class CatalogError(RuntimeError):
    """Catalog data is unavailable or invalid."""


class NativeExerciseConflict(ValueError):
    """A label or enum identifies multiple category/enum records."""


@dataclass(frozen=True, slots=True)
class GarminExercise:
    category: str
    enum: str
    name: str


@dataclass(frozen=True, slots=True)
class GarminCatalog:
    records: tuple[GarminExercise, ...]

    def __post_init__(self) -> None:
        if not self.records:
            raise CatalogError("Garmin exercise catalog is empty")
        pairs = [(r.category, r.enum) for r in self.records]
        if len(set(pairs)) != len(pairs):
            raise CatalogError("Duplicate Garmin category/enum pair")
        for record in self.records:
            if not _valid_token(record.category) or not _valid_token(record.enum) or not _valid_name(record.name):
                raise CatalogError("Invalid Garmin exercise catalog record")

    def lookup(self, value: str) -> tuple[GarminExercise, ...]:
        """Return distinct exact normalized display/enum matches."""
        key = normalize(value)
        found = {r for r in self.records if normalize(r.name) == key or normalize(r.enum) == key} if key else set()
        return tuple(sorted(found, key=lambda r: (r.category, r.enum, r.name)))


def parse_qualified_identity(value: str) -> tuple[str, str] | None:
    """Recognize only syntactically valid CATEGORY/ENUM tokens."""
    match = _QUALIFIED_IDENTITY.fullmatch(value)
    return (match.group(1).upper(), match.group(2).upper()) if match else None


def lookup_native_records(value: str, catalog: GarminCatalog) -> tuple[GarminExercise, ...]:
    """Resolve a qualified pair exactly, otherwise perform normalized label lookup."""
    qualified = parse_qualified_identity(value)
    if qualified is not None:
        category, enum = qualified
        return tuple(record for record in catalog.records
                     if record.category == category and record.enum == enum)
    found = {record for record in catalog.lookup(value)}
    return tuple(sorted(found, key=lambda record: (record.category, record.enum)))


def native_mapping(value: str, catalog: GarminCatalog) -> dict[str, str | None] | None:
    """Return one canonical identity or report an exact-pair ambiguity."""
    records = lookup_native_records(value, catalog)
    pairs = {(record.category, record.enum) for record in records}
    if len(pairs) > 1:
        rendered = ", ".join(f"{category}/{enum}" for category, enum in sorted(pairs))
        raise NativeExerciseConflict(f"conflicting Garmin mappings: {rendered}")
    if not pairs:
        return None
    category, enum = next(iter(pairs))
    qualified = parse_qualified_identity(value) is not None
    record = records[0]
    category_only = (
        not qualified
        and value.upper() in CATEGORY_ONLY_ALIASES
        and record.category == record.enum
    )
    return {"category": category, "name": None if category_only else enum}


def normalize(value: str) -> str:
    """Normalize as the shared catalog does, treating enum underscores as spaces."""
    if not isinstance(value, str):
        return ""
    return normalize_exercise_identity(value.replace("_", " "))


def _valid_token(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"_?[A-Z0-9]+(?:_[A-Z0-9]+)*", value))


def _valid_name(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip() and not any(ord(c) < 32 for c in value)


def _unescape_java(value: str) -> str:
    result: list[str] = []
    index = 0
    simple = {"t": "\t", "n": "\n", "r": "\r", "f": "\f"}
    while index < len(value):
        char = value[index]
        if char != "\\":
            result.append(char)
            index += 1
            continue
        index += 1
        if index == len(value):
            result.append("\\")
            break
        escaped = value[index]
        if escaped == "u":
            digits = value[index + 1:index + 5]
            if len(digits) != 4 or not re.fullmatch(r"[0-9a-fA-F]{4}", digits):
                raise CatalogError("Invalid Java properties Unicode escape")
            result.append(chr(int(digits, 16)))
            index += 5
        else:
            result.append(simple.get(escaped, escaped))
            index += 1
    decoded: list[str] = []
    index = 0
    while index < len(result):
        codepoint = ord(result[index])
        if 0xD800 <= codepoint <= 0xDBFF:
            if index + 1 >= len(result) or not 0xDC00 <= ord(result[index + 1]) <= 0xDFFF:
                raise CatalogError("Invalid lone surrogate in Java properties Unicode escape")
            low = ord(result[index + 1])
            decoded.append(chr(0x10000 + ((codepoint - 0xD800) << 10) + low - 0xDC00))
            index += 2
        elif 0xDC00 <= codepoint <= 0xDFFF:
            raise CatalogError("Invalid lone surrogate in Java properties Unicode escape")
        else:
            decoded.append(result[index])
            index += 1
    return "".join(decoded)


def _property_lines(text: str) -> list[str]:
    logical: list[str] = []
    pending = ""
    for physical in text.splitlines():
        line = physical.lstrip() if pending else physical
        if not pending and line.lstrip().startswith(("#", "!")):
            continue
        pending += line
        slashes = len(pending) - len(pending.rstrip("\\"))
        if slashes % 2:
            pending = pending[:-1]
            continue
        logical.append(pending)
        pending = ""
    if pending:
        logical.append(pending)
    return logical


def _parse_properties(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in _property_lines(text):
        stripped = line.lstrip()
        if not stripped or stripped.startswith(("#", "!")):
            continue
        split = re.search(r"(?<!\\)([=:\s])", stripped)
        if split:
            key = stripped[:split.start()].rstrip()
            delimiter = split.group(1)
            value = stripped[split.end():]
            if delimiter.isspace():
                value = value.lstrip()
                if value.startswith(("=", ":")):
                    value = value[1:].lstrip()
            else:
                value = value.lstrip()
        else:
            key, value = stripped, ""
        key, value = _unescape_java(key), _unescape_java(value)
        if key in result:
            raise CatalogError(f"Duplicate translation property {key!r}")
        result[key] = value
    return result


def _decode_json(payload: object) -> object:
    if not isinstance(payload, str):
        return payload

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise CatalogError(f"duplicate JSON key {key!r}")
            result[key] = value
        return result
    try:
        return json.loads(payload, object_pairs_hook=pairs)
    except json.JSONDecodeError as exc:
        raise CatalogError("Malformed Garmin Exercises.json payload") from exc


def parse_catalog(exercises: object, properties: str) -> GarminCatalog:
    """Parse Garmin's keyed category/exercise objects and qualified Java labels."""
    data = _decode_json(exercises)
    categories = data.get("categories") if isinstance(data, dict) else None
    if not isinstance(categories, dict) or not categories:
        raise CatalogError("Malformed Garmin Exercises.json categories")
    if not isinstance(properties, str) or not properties.strip():
        raise CatalogError("Malformed Garmin exercise translations")
    property_map = _parse_properties(properties)
    records: list[GarminExercise] = []
    for category, category_data in categories.items():
        if not _valid_token(category) or not isinstance(category_data, dict):
            raise CatalogError("Malformed Garmin exercise category")
        exercises_by_enum = category_data.get("exercises")
        if not isinstance(exercises_by_enum, dict) or not exercises_by_enum:
            raise CatalogError("Malformed or empty Garmin category exercises")
        for enum, metadata in exercises_by_enum.items():
            if not _valid_token(enum) or not isinstance(metadata, dict):
                raise CatalogError("Malformed Garmin exercise enum or metadata")
            records.append(GarminExercise(category, enum, enum))
    pairs = {(record.category, record.enum) for record in records}
    labels: dict[tuple[str, str], str] = {}
    # Exact whole-key matching is essential: splitting on underscores loses identity.
    for category, enum in pairs:
        label = property_map.get(f"{category}_{enum}")
        if label:
            labels[(category, enum)] = label
    coverage = len(labels) / len(records)
    if coverage < MIN_LABEL_COVERAGE:
        raise CatalogError(f"Garmin translation coverage too low: {coverage:.1%}")
    catalog_records = tuple(GarminExercise(r.category, r.enum, labels.get((r.category, r.enum), r.enum))
                            for r in records)
    return GarminCatalog(catalog_records)


def default_cache_path() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME")
    root = Path(xdg).expanduser() if xdg and Path(xdg).is_absolute() else Path.home() / ".cache"
    return root / "training-sync" / "garmin" / "exercise-catalog.json"


def _fetch() -> tuple[object, str]:
    # Public endpoints must not inherit credentials from environment or netrc.
    with requests.Session() as session:
        session.trust_env = False
        first = session.get(EXERCISES_URL, timeout=30)
        first.raise_for_status()
        second = session.get(TRANSLATIONS_URL, timeout=30)
        second.raise_for_status()
        return first.text, second.text


@dataclass(frozen=True, slots=True)
class CatalogSnapshot:
    catalog: GarminCatalog
    fetched_at: datetime
    source: str


class CatalogService:
    """One service instance is one consumer operation and permits one fetch."""

    def __init__(self, path: Path | str | None = None, *, fetcher: Callable[[], tuple[object, str]] | None = None,
                 clock: Callable[[], datetime] | None = None):
        self.path = Path(path) if path is not None else default_cache_path()
        self.fetcher = fetcher or _fetch
        self.clock = clock or (lambda: datetime.now(UTC))
        self._attempted = False
        self._snapshot: CatalogSnapshot | None = None
        self._cache = self._read_cache()

    def _read_cache(self) -> CatalogSnapshot | None:
        try:
            raw = _decode_json(self.path.read_text(encoding="utf-8"))
            version = raw.get("schema_version") if isinstance(raw, dict) else None
            if not isinstance(version, int) or isinstance(version, bool) or version != SCHEMA_VERSION:
                raise CatalogError("Unsupported cache schema")
            stamp = datetime.fromisoformat(raw["fetched_at"])
            now = self.clock().astimezone(UTC)
            if stamp.tzinfo is None or stamp.utcoffset() != timedelta(0) or stamp > now:
                raise CatalogError("Cache timestamp must be a valid past UTC time")
            records = raw["records"]
            if not isinstance(records, list):
                raise CatalogError("Malformed cache records")
            catalog = GarminCatalog(tuple(GarminExercise(r["category"], r["enum"], r["name"]) for r in records
                                          if isinstance(r, dict)))
            if len(catalog.records) != len(records):
                raise CatalogError("Malformed cache record")
            return CatalogSnapshot(catalog, stamp.astimezone(UTC), "cache")
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError, CatalogError) as exc:
            logger.warning("Ignoring invalid Garmin exercise cache: %s", exc)
            return None

    def _store(self, snapshot: CatalogSnapshot) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"schema_version": SCHEMA_VERSION, "fetched_at": snapshot.fetched_at.isoformat().replace("+00:00", "Z"),
                "records": [{"category": r.category, "enum": r.enum, "name": r.name} for r in snapshot.catalog.records]}
        fd, name = tempfile.mkstemp(prefix=".exercise-catalog-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
        except Exception:
            try:
                os.unlink(name)
            except FileNotFoundError:
                pass
            raise

    def _download(self) -> CatalogSnapshot:
        if self._attempted:
            raise CatalogError("Garmin catalog refresh already attempted for this operation")
        self._attempted = True
        try:
            exercises, properties = self.fetcher()
            catalog = parse_catalog(exercises, properties)
            if self._cache and len(catalog.records) < len(self._cache.catalog.records):
                shrink = 1 - len(catalog.records) / len(self._cache.catalog.records)
                if shrink > MAX_SHRINK_FRACTION:
                    raise CatalogError(f"Suspiciously truncated Garmin exercise catalog ({shrink:.1%} shrink)")
            fetched = self.clock()
            if fetched.tzinfo is None:
                raise CatalogError("Clock must return a timezone-aware datetime")
            snapshot = CatalogSnapshot(catalog, fetched.astimezone(UTC), "network")
            self._store(snapshot)
            self._cache = snapshot
            return snapshot
        except Exception as exc:
            raise CatalogError(f"Garmin catalog refresh failed: {exc}") from exc

    def get(self) -> CatalogSnapshot:
        if self._snapshot is not None:
            return self._snapshot
        if self._cache and self.clock().astimezone(UTC) - self._cache.fetched_at < MAX_AGE:
            self._snapshot = self._cache
            return self._snapshot
        try:
            self._snapshot = self._download()
        except CatalogError as exc:
            if self._cache:
                logger.warning("Using stale Garmin exercise catalog after refresh failure: %s", exc)
                self._snapshot = self._cache
            else:
                raise CatalogError(f"No valid Garmin exercise catalog is available (network required): {exc}") from exc
        return self._snapshot

    def refresh_on_miss(self) -> CatalogSnapshot:
        if self._attempted:
            return self.get()
        try:
            self._snapshot = self._download()
        except CatalogError as exc:
            if self._snapshot or self._cache:
                logger.warning("Keeping Garmin exercise catalog after miss refresh failure: %s", exc)
                self._snapshot = self._snapshot or self._cache
            else:
                raise
        return self._snapshot

    def refresh(self) -> CatalogSnapshot:
        self._snapshot = self._download()
        return self._snapshot

    def status(self) -> dict[str, object]:
        """Read local cache metadata only; never trigger network access."""
        cache = self._cache
        now = self.clock().astimezone(UTC)
        age = now - cache.fetched_at if cache else None
        return {"valid": cache is not None,
                "fetched_at": cache.fetched_at.isoformat().replace("+00:00", "Z") if cache else None,
                "count": len(cache.catalog.records) if cache else 0,
                "source": cache.source if cache else "none",
                "age_seconds": age.total_seconds() if age is not None else None,
                "fresh": age is not None and age < MAX_AGE}
