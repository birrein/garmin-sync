from pathlib import Path

import pytest

from training_sync.garmin.native_catalog import CatalogService


@pytest.fixture(autouse=True)
def deterministic_garmin_catalog(monkeypatch, tmp_path):
    """Keep workflow tests offline and isolate every operation's catalog cache."""
    fixture_dir = Path(__file__).parent / "fixtures"
    catalog_data = (fixture_dir / "garmin_native_catalog.json").read_text(encoding="utf-8")
    translations = (fixture_dir / "garmin_native_catalog.properties").read_text(encoding="utf-8")
    def service_factory():
        return CatalogService(
            tmp_path / "garmin-cache" / "exercise-catalog.json",
            fetcher=lambda: (catalog_data, translations),
        )
    for module in (
        "training_sync.garmin.planned_workouts",
        "training_sync.garmin.exercise_mapping",
        "training_sync.garmin.payloads",
        "training_sync.garmin.import_strength",
        "training_sync.use_cases.manage_planned_workouts",
    ):
        imported = __import__(module, fromlist=["CatalogService"])
        monkeypatch.setattr(imported, "CatalogService", service_factory)
