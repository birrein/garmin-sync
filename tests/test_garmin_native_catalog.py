import json
from datetime import UTC, datetime, timedelta

import pytest

from training_sync.garmin.native_catalog import (
    CatalogError,
    CatalogService,
    _fetch,
    parse_catalog,
)


def payload():
    return {
        "categories": {
            "PULL_UP": {"exercises": {
                "LAT_PULLDOWN": {"primaryMuscles": [], "secondaryMuscles": []},
                "_30_DEGREE_LAT_PULLDOWN": {"primaryMuscles": [], "secondaryMuscles": []},
            }},
            "SUSPENSION": {"exercises": {
                "PULL_UP": {"primaryMuscles": [], "secondaryMuscles": []},
            }},
        }
    }


def labels():
    return ("PULL_UP_LAT_PULLDOWN=Lat Pull-down\n"
            "PULL_UP__30_DEGREE_LAT_PULLDOWN=30-degree Lat Pull-down\n"
            "exercise_type_LAT_PULLDOWN=Global label\n"
            "SUSPENSION_PULL_UP=Suspension Pull-up\n")


def test_parser_keeps_category_enum_identity_and_qualified_labels():
    catalog = parse_catalog(payload(), labels())
    assert [(r.category, r.enum, r.name) for r in catalog.records] == [
        ("PULL_UP", "LAT_PULLDOWN", "Lat Pull-down"),
        ("PULL_UP", "_30_DEGREE_LAT_PULLDOWN", "30-degree Lat Pull-down"),
        ("SUSPENSION", "PULL_UP", "Suspension Pull-up"),
    ]
    assert catalog.lookup("Lat Pulldown") == (catalog.records[0],)
    assert catalog.lookup("Lat Pull-down") == (catalog.records[0],)
    assert catalog.lookup("LAT_PULLDOWN") == (catalog.records[0],)
    assert catalog.records[1].enum == "_30_DEGREE_LAT_PULLDOWN"


def test_missing_label_falls_back_to_enum_and_malformed_or_duplicate_records_reject():
    data = {"categories": {"PULL_UP": {"exercises": {
        f"EXERCISE_{index}": {} for index in range(10)
    }}}}
    property_text = "".join(f"PULL_UP_EXERCISE_{index}=Exercise {index}\n" for index in range(9))
    catalog = parse_catalog(data, property_text)
    assert catalog.records[-1].name == "EXERCISE_9"
    with pytest.raises(CatalogError):
        parse_catalog({"categories": {}}, "")
    duplicate = payload()
    duplicate["categories"]["PULL_UP"]["exercises"]["LAT_PULLDOWN2"] = {}
    with pytest.raises(CatalogError):
        parse_catalog(duplicate, "")


def test_java_properties_whitespace_around_separator_and_leading_space():
    text = "  PULL_UP_LAT_PULLDOWN   =   Lat Pull-down\n"
    text += "  PULL_UP__30_DEGREE_LAT_PULLDOWN : 30-degree Lat Pull-down\n"
    text += " SUSPENSION_PULL_UP=Suspension Pull-up\n"
    catalog = parse_catalog(payload(), text)
    assert catalog.records[0].name == "Lat Pull-down"
    assert catalog.records[1].name == "30-degree Lat Pull-down"


def test_parser_rejects_low_label_coverage_and_duplicate_property_or_json_keys():
    with pytest.raises(CatalogError, match="translation coverage"):
        parse_catalog(payload(), "exercise_type_LAT_PULLDOWN=Global label\n")
    with pytest.raises(CatalogError, match="Duplicate translation"):
        parse_catalog(payload(), "PULL_UP_LAT_PULLDOWN=A\nPULL_UP_LAT_PULLDOWN=B\n")
    with pytest.raises(CatalogError, match="duplicate JSON key"):
        parse_catalog('{"categories":{},"categories":{}}', labels())


def test_java_properties_escapes_and_continuations_are_supported():
    catalog = parse_catalog(payload(), "PULL_UP_LAT_PULLDOWN=Lat Pull\\\n  -down\\u0021\n"
                            "PULL_UP__30_DEGREE_LAT_PULLDOWN=30-degree Lat Pull-down\n"
                            "SUSPENSION_PULL_UP=Suspension Pull-up\n")
    assert catalog.records[0].name == "Lat Pull-down!"


def test_cold_fetch_persists_valid_cache_and_fresh_get_does_not_refetch(tmp_path):
    calls = []
    fetch = lambda: (calls.append(1) or payload(), labels())
    service = CatalogService(tmp_path / "cache.json", fetcher=fetch,
                             clock=lambda: datetime(2025, 1, 1, tzinfo=UTC))
    first = service.get()
    assert len(first.catalog.records) == 3
    assert service.get().catalog == first.catalog
    assert len(calls) == 1
    stored = json.loads((tmp_path / "cache.json").read_text())
    assert stored["schema_version"] == 1
    assert stored["records"][0] == {
        "category": "PULL_UP", "enum": "LAT_PULLDOWN", "name": "Lat Pull-down"
    }


def test_stale_refresh_failure_uses_valid_cache_and_unknown_retry_once(tmp_path, caplog):
    now = datetime(2025, 1, 10, tzinfo=UTC)
    path = tmp_path / "cache.json"
    service = CatalogService(path, fetcher=lambda: (payload(), labels()),
                             clock=lambda: now - timedelta(days=8))
    service.get()
    attempts = []
    stale = CatalogService(path, fetcher=lambda: (attempts.append(1) or (_ for _ in ()).throw(OSError("offline"))),
                           clock=lambda: now)
    snapshot = stale.get()
    assert snapshot.source == "cache"
    assert len(attempts) == 1
    forced = CatalogService(path, fetcher=lambda: (attempts.append(1) or (_ for _ in ()).throw(OSError("offline"))),
                            clock=lambda: now)
    with pytest.raises(CatalogError, match="refresh"):
        forced.refresh()
    assert len(attempts) == 2


def test_unknown_retry_refreshes_once_after_fresh_cache_and_keeps_snapshot(tmp_path):
    path = tmp_path / "cache.json"
    CatalogService(path, fetcher=lambda: (payload(), labels())).get()
    attempts = []
    service = CatalogService(path, fetcher=lambda: (attempts.append(1) or (payload(), labels())))
    original = service.get()
    refreshed = service.refresh_on_miss()
    assert refreshed.source == "network"
    assert refreshed.catalog == original.catalog
    assert service.refresh_on_miss() is refreshed
    assert len(attempts) == 1


def test_boolean_schema_version_is_rejected(tmp_path):
    path = tmp_path / "cache.json"
    raw = {"schema_version": True, "fetched_at": "2025-01-01T00:00:00Z", "records": [
        {"category": "PULL_UP", "enum": "LAT_PULLDOWN", "name": "Lat Pull-down"}
    ]}
    path.write_text(json.dumps(raw))
    service = CatalogService(path, fetcher=lambda: pytest.fail("invalid cache fetched network"),
                             clock=lambda: datetime(2025, 1, 1, tzinfo=UTC))
    assert service.status()["valid"] is False


def test_invalid_cache_is_ignored_and_cold_network_failure_is_clear(tmp_path):
    path = tmp_path / "cache.json"
    path.write_text('{"schema_version": 1, "fetched_at": "bad", "records": []}')
    attempts = []
    service = CatalogService(path, fetcher=lambda: (attempts.append(1) or (_ for _ in ()).throw(OSError("offline"))))
    assert service.status()["valid"] is False
    with pytest.raises(CatalogError, match="network required"):
        service.get()
    assert len(attempts) == 1


def test_status_reports_freshness_and_rejects_future_cache_timestamp(tmp_path):
    now = datetime(2025, 1, 1, tzinfo=UTC)
    path = tmp_path / "cache.json"
    CatalogService(path, fetcher=lambda: (payload(), labels()), clock=lambda: now).get()
    service = CatalogService(path, fetcher=lambda: pytest.fail("status fetched network"), clock=lambda: now)
    status = service.status()
    assert status["fresh"] is True
    assert status["age_seconds"] == 0
    raw = json.loads(path.read_text())
    raw["fetched_at"] = "2025-01-02T00:00:00Z"
    path.write_text(json.dumps(raw))
    invalid = CatalogService(path, fetcher=lambda: pytest.fail("status fetched network"), clock=lambda: now)
    assert invalid.status()["valid"] is False


def test_miss_refresh_failure_warns_and_preserves_cached_snapshot(tmp_path, caplog):
    path = tmp_path / "cache.json"
    CatalogService(path, fetcher=lambda: (payload(), labels())).get()
    service = CatalogService(path, fetcher=lambda: (_ for _ in ()).throw(OSError("offline")))
    snapshot = service.get()
    assert service.refresh_on_miss() is snapshot
    assert "miss refresh failure" in caplog.text


def test_large_catalog_shrink_is_rejected_but_small_shrink_is_allowed(tmp_path):
    path = tmp_path / "cache.json"
    many = {"categories": {"PULL_UP": {"exercises": {
        f"EXERCISE_{index}": {} for index in range(10)
    }}}}
    props = "".join(f"PULL_UP_EXERCISE_{index}=Exercise {index}\n" for index in range(10))
    CatalogService(path, fetcher=lambda: (many, props)).refresh()
    fewer = {"categories": {"PULL_UP": {"exercises": {
        f"EXERCISE_{index}": {} for index in range(7)
    }}}}
    fewer_props = "".join(f"PULL_UP_EXERCISE_{index}=Exercise {index}\n" for index in range(7))
    with pytest.raises(CatalogError, match="shrink"):
        CatalogService(path, fetcher=lambda: (fewer, fewer_props)).refresh()
    small = {"categories": {"PULL_UP": {"exercises": {
        f"EXERCISE_{index}": {} for index in range(9)
    }}}}
    small_props = "".join(f"PULL_UP_EXERCISE_{index}=Exercise {index}\n" for index in range(9))
    assert len(CatalogService(path, fetcher=lambda: (small, small_props)).refresh().catalog.records) == 9


def test_atomic_write_failure_cleans_temporary_file_and_preserves_cache(tmp_path, monkeypatch):
    path = tmp_path / "cache.json"
    CatalogService(path, fetcher=lambda: (payload(), labels())).refresh()
    before = path.read_bytes()
    service = CatalogService(path, fetcher=lambda: (payload(), labels()))
    monkeypatch.setattr("training_sync.garmin.native_catalog.os.replace", lambda *_: (_ for _ in ()).throw(OSError("replace failed")))
    with pytest.raises(CatalogError, match="replace failed"):
        service.refresh()
    assert path.read_bytes() == before
    assert list(tmp_path.glob(".exercise-catalog-*")) == []


def test_public_fetcher_does_not_use_netrc_auth(tmp_path, monkeypatch):
    import requests

    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".netrc").write_text(
        "machine connect.garmin.com login synthetic-user password synthetic-password\n"
    )
    seen = []

    def fake_send(session, request, **kwargs):
        seen.append((session.trust_env, request.headers.get("Authorization"), kwargs.get("timeout")))
        response = requests.Response()
        response.status_code = 200
        response.url = request.url
        if "Exercises.json" in request.url:
            response._content = json.dumps(payload()).encode()
            response.headers["Content-Type"] = "application/json"
        else:
            response._content = labels().encode()
        return response

    monkeypatch.setattr(requests.Session, "send", fake_send)
    exercise_payload, translations = _fetch()
    assert exercise_payload
    assert translations == labels()
    assert len(seen) == 2
    assert all(trust_env is False and auth is None and timeout == 30 for trust_env, auth, timeout in seen)


def test_explicit_refresh_failure_keeps_cache_and_reports_failure(tmp_path):
    path = tmp_path / "cache.json"
    CatalogService(path, fetcher=lambda: (payload(), labels())).refresh()
    before = path.read_bytes()
    service = CatalogService(path, fetcher=lambda: (_ for _ in ()).throw(OSError("offline")))
    with pytest.raises(CatalogError):
        service.refresh()
    assert path.read_bytes() == before
