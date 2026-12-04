from pathlib import Path

import pytest

import training_sync.garmin.exercise_mapping as mapping_module
import training_sync.garmin.import_strength as import_module
from training_sync.domain.exercise_catalog import (
    ExerciseCatalog,
    ExerciseIdentity,
    ProviderBinding,
    load_packaged_exercise_catalog,
)
from training_sync.domain.strength_workout import (
    StrengthExercise,
    StrengthSet,
    StrengthWorkout,
)
from training_sync.garmin.activity import decode_activity
from training_sync.garmin.exercise_mapping import FITBOD_CUSTOM_MAP, get_mapping
from training_sync.garmin.native_catalog import (
    CatalogError,
    CatalogService,
    GarminCatalog,
    GarminExercise,
    parse_catalog,
)
from training_sync.garmin.payloads import build_exercise_sets_payload


def test_verified_exact_fitbod_binding_maps_completed_import_without_legacy_policy(monkeypatch):
    catalog = ExerciseCatalog((
        ExerciseIdentity(
            key="verified_import_route",
            name="Verified Canonical Exercise",
            aliases=("Verified Global Alias",),
            providers={
                "fitbod": ProviderBinding(
                    "Distinct Fitbod Exact Name", aliases=("Distinct Fitbod Alias",),
                    verification="user-confirmed",
                ),
                "garmin": ProviderBinding(
                    "Verified Garmin Exercise",
                    category="ROW",
                    enum="VERIFIED_GARMIN_ENUM",
                    verification="verified",
                ),
            },
        ),
    ))
    monkeypatch.setattr(mapping_module, "load_packaged_exercise_catalog", lambda: catalog)
    expected = {
        "category": "ROW",
        "name": "VERIFIED_GARMIN_ENUM",
        "probability": 100.0,
    }

    for name in (
        "Verified Canonical Exercise",
        "Verified Global Alias",
        "Distinct Fitbod Exact Name",
        "Distinct Fitbod Alias",
    ):
        assert get_mapping(name, {}) == expected


def test_approximate_or_unverified_import_bindings_stay_unknown(monkeypatch, caplog):
    catalog = ExerciseCatalog((
        ExerciseIdentity(
            key="approximate_import_route",
            name="Approximate Source",
            providers={
                "fitbod": ProviderBinding("Approximate Fitbod Source"),
                "garmin": ProviderBinding(
                    "Approximate Garmin Target",
                    equivalence="approximate",
                    category="ROW",
                    enum="APPROXIMATE_ENUM",
                    verification="Similarity only",
                ),
            },
        ),
        ExerciseIdentity(
            key="unverified_import_route",
            name="Unverified Source",
            providers={
                "fitbod": ProviderBinding("Unverified Fitbod Source"),
                "garmin": ProviderBinding(
                    "Unverified Garmin Target",
                    category="ROW",
                    enum="UNVERIFIED_ENUM",
                ),
            },
        ),
    ))
    monkeypatch.setattr(mapping_module, "load_packaged_exercise_catalog", lambda: catalog)

    for name in ("Approximate Fitbod Source", "Unverified Fitbod Source"):
        assert get_mapping(name, {}) == {
            "category": "UNKNOWN",
            "name": None,
            "probability": 100.0,
        }
    assert "Exercise 'APPROXIMATE FITBOD SOURCE' not found. Sent as UNKNOWN." in caplog.text
    assert "Exercise 'UNVERIFIED FITBOD SOURCE' not found. Sent as UNKNOWN." in caplog.text


@pytest.mark.parametrize("source_equivalence,source_verification", [("exact", "unverified"), ("exact", "not independently re-verified"), ("exact", None), ("approximate", "verified")])
def test_completed_import_rejects_explicitly_unverified_or_approximate_source_names(
    monkeypatch, source_equivalence, source_verification
):
    catalog = ExerciseCatalog((
        ExerciseIdentity(
            key="source_policy",
            name="Global identity remains separate",
            providers={
                "fitbod": ProviderBinding(
                    "Restricted Fitbod Name", equivalence=source_equivalence,
                    verification=source_verification,
                ),
                "garmin": ProviderBinding(
                    "Verified target", category="ROW", enum="VERIFIED_TARGET",
                    verification="verified",
                ),
            },
        ),
    ))
    monkeypatch.setattr(mapping_module, "load_packaged_exercise_catalog", lambda: catalog)
    expected = {"category": "ROW", "name": "VERIFIED_TARGET", "probability": 100.0}

    assert get_mapping("Restricted Fitbod Name", {})["category"] == "UNKNOWN"
    assert get_mapping("Global identity remains separate", {}) == expected


def test_global_identity_remains_eligible_when_its_name_is_an_unverified_provider_alias(monkeypatch):
    catalog = ExerciseCatalog((
        ExerciseIdentity(
            key="same_global_and_provider_label", name="Shared label",
            providers={
                "fitbod": ProviderBinding(
                    "Shared label", verification="not independently re-verified"
                ),
                "garmin": ProviderBinding(
                    "Verified target", category="ROW", enum="SHARED_TARGET",
                    verification="verified",
                ),
            },
        ),
    ))
    monkeypatch.setattr(mapping_module, "load_packaged_exercise_catalog", lambda: catalog)

    assert get_mapping("Shared label", {}) == {
        "category": "ROW", "name": "SHARED_TARGET", "probability": 100.0
    }


def test_conflicting_new_import_routes_are_rejected_not_overwritten(monkeypatch):
    catalog = ExerciseCatalog((
        ExerciseIdentity(
            key="first_route",
            name="Shared Exact Source",
            providers={
                "fitbod": ProviderBinding("Fitbod Shared Source", verification="user-confirmed"),
                "garmin": ProviderBinding(
                    "First Garmin", category="ROW", enum="FIRST_ENUM",
                    verification="verified",
                ),
            },
        ),
        ExerciseIdentity(
            key="second_route",
            name="Other Global Name",
            providers={
                "fitbod": ProviderBinding("Fitbod Shared Source", verification="user-confirmed"),
                "garmin": ProviderBinding(
                    "Second Garmin", category="ROW", enum="FIRST_ENUM",
                    verification="verified",
                ),
            },
        ),
    ))
    monkeypatch.setattr(mapping_module, "load_packaged_exercise_catalog", lambda: catalog)

    with pytest.raises(ValueError, match="Conflicting exact Garmin import routes"):
        get_mapping("Fitbod Shared Source", {})


def test_garmin_payload_decoding_is_owned_by_garmin_adapter():
    activity = decode_activity(
        {
            "activityId": 42,
            "activityName": "Morning Ride",
            "activityType": {"typeKey": "cycling"},
            "startTimeLocal": "2026-07-28 07:30:00",
            "duration": 60,
        }
    )

    assert activity.activity_id == 42
    assert activity.duration_ms == 60_000


@pytest.mark.parametrize("mode", ["native_and_dict", "native_and_service", "dict_and_service"])
def test_completed_import_rejects_conflicting_injected_catalog_modes(mode):
    native = GarminCatalog((GarminExercise("ROW", "FACE_PULL", "Face Pull"),))
    service = type("Service", (), {"get": lambda self: None})()
    dictionary = {"FACE PULL": {"category": "ROW", "name": "FACE_PULL"}}
    kwargs = {
        "native_and_dict": {"native_catalog": native, "garmin_dict": dictionary},
        "native_and_service": {"native_catalog": native, "catalog_service": service},
        "dict_and_service": {"garmin_dict": dictionary, "catalog_service": service},
    }[mode]

    with pytest.raises(ValueError, match="exactly one Garmin catalog source"):
        get_mapping("Face Pull", **kwargs)


def test_face_pull_uses_row_mapping_instead_of_suspension():
    garmin_dict = {
        "FACE PULL": {"category": "SUSPENSION", "name": "FACE_PULL"},
    }

    assert get_mapping("Face Pull", garmin_dict) == {
        "category": "ROW",
        "name": "FACE_PULL",
        "probability": 100.0,
    }


def test_cable_face_pull_maps_to_garmin_face_pull():
    assert get_mapping("Cable Face Pull", {}) == {
        "category": "ROW",
        "name": "FACE_PULL",
        "probability": 100.0,
    }


def test_generic_pull_up_maps_to_standard_garmin_pull_up():
    assert get_mapping("Pull Up", {}) == {
        "category": "PULL_UP",
        "name": "PULL_UP",
        "probability": 100.0,
    }


def test_fitbod_upper_body_aliases_use_garmin_enum_names():
    assert get_mapping("Single Arm Preacher Curl", {}) == {
        "category": "CURL",
        "name": "ONE_ARM_PREACHER_CURL",
        "probability": 100.0,
    }
    assert get_mapping("Skullcrusher", {}) == {
        "category": "TRICEPS_EXTENSION",
        "name": "LYING_EZ_BAR_TRICEPS_EXTENSION",
        "probability": 100.0,
    }
    assert get_mapping("Hammer Curls", {}) == {
        "category": "CURL",
        "name": "DUMBBELL_HAMMER_CURL",
        "probability": 100.0,
    }


def test_legacy_fitbod_mapping_is_derived_from_packaged_catalog():
    catalog = load_packaged_exercise_catalog()
    mappings = {
        alias.upper(): {
            "category": garmin.category,
            "name": garmin.enum,
        }
        for exercise in catalog.exercises
        if (binding := exercise.providers.get("fitbod"))
        if (garmin := exercise.providers.get("garmin"))
        if garmin.mapping_policy == "legacy_override"
        for alias in (binding.name, *binding.aliases)
    }

    assert FITBOD_CUSTOM_MAP == mappings
    assert len(FITBOD_CUSTOM_MAP) == 22
    assert all(
        exercise.providers["fitbod"].category is None
        and exercise.providers["fitbod"].enum is None
        for exercise in catalog.exercises
        if "fitbod" in exercise.providers
    )
    katana = catalog.resolve("Katana")
    assert katana.providers["garmin"].mapping_policy == "authorized_approximation"
    assert sum(
        exercise.providers.get("garmin") is not None
        and exercise.providers["garmin"].mapping_policy == "legacy_override"
        for exercise in catalog.exercises
    ) == 15


def test_user_confirmed_katana_import_names_use_authorized_garmin_enum():
    expected = {
        "category": "TRICEPS_EXTENSION",
        "name": "CABLE_OVERHEAD_TRICEPS_EXTENSION",
        "probability": 100.0,
    }

    assert get_mapping("Single Arm Overhead Cable Tricep Extension", {}) == expected
    assert get_mapping("Extensión de Tríceps a Una Mano por Encima de la Cabeza en Polea", {}) == expected
    assert "KATANA" not in FITBOD_CUSTOM_MAP
    assert get_mapping("Katana unilateral", {}) == expected
    assert get_mapping("Single-arm cable overhead triceps extension", {}) == expected


def test_completed_import_payload_maps_katana_identity_without_unsupported_cue_field():
    workout = StrengthWorkout(
        date="2026-07-28",
        title="Katana unilateral",
        exercises=[
            StrengthExercise("Katana unilateral", [StrengthSet(reps=12, weight_kg=7.5)])
        ],
    )

    payload = build_exercise_sets_payload(workout, [], {})

    assert payload[0]["exercises"] == [
        {
            "category": "TRICEPS_EXTENSION",
            "name": "CABLE_OVERHEAD_TRICEPS_EXTENSION",
            "probability": 100.0,
        }
    ]
    assert "instructions" not in payload[0]["exercises"][0]
    assert payload[0]["setType"] == "ACTIVE"


def test_skill_only_and_weaker_catalog_suggestions_do_not_change_import_routing():
    unknown_routes = (
        "Tuck Dragon Flag",
        "Dumbbell Rear Delt Raise",
        "Back Squat",
        "Standing Barbell Calf Raise",
        "Hanging Leg Raise",
        "Hanging Knee Raise",
        "Barbell Incline Bench Press",
        "Bent Over Barbell Row",
        "Dumbbell Bulgarian Split Squat",
        "Reverse Nordic Curl",
        "Curl femoral acostado unilateral en polea",
        "Sissy Squat",
        "Curl de femorales acostado",
    )
    for name in unknown_routes:
        assert get_mapping(name, {})["category"] == "UNKNOWN"

    preserved_routes = {
        "Pull Up": ("PULL_UP", "PULL_UP"),
        "Dip": ("TRICEPS_EXTENSION", "BODY_WEIGHT_DIP"),
        "Barbell Bench Press": ("BENCH_PRESS", "BARBELL_BENCH_PRESS"),
        "Incline Dumbbell Curl": ("CURL", "INCLINE_DUMBBELL_BICEPS_CURL"),
        "Dumbbell Fly": ("FLYE", "DUMBBELL_FLYE"),
        "Dumbbell Bicep Curl": ("CURL", "DUMBBELL_BICEPS_CURL"),
    }
    for name, (category, enum) in preserved_routes.items():
        assert get_mapping(name, {})["category"] == category
        assert get_mapping(name, {})["name"] == enum


def test_nonlegacy_workflow_labels_are_safe_completed_import_inputs():
    fixture_dir = Path(__file__).parent / "fixtures"
    canonical = parse_catalog(
        (fixture_dir / "garmin_native_catalog.json").read_text(encoding="utf-8"),
        (fixture_dir / "garmin_native_catalog.properties").read_text(encoding="utf-8"),
    )
    catalog = load_packaged_exercise_catalog()
    tested_labels = []
    for exercise in catalog.exercises:
        binding = exercise.providers.get("garmin")
        if binding is not None and binding.mapping_policy is None:
            mapping = get_mapping(binding.name, native_catalog=canonical)
            assert (mapping["category"], mapping["name"]) == (
                binding.category, binding.enum
            ), binding.name
            tested_labels.append(binding.name)
    assert tested_labels
    assert get_mapping("Pull Up", native_catalog=canonical)["category"] == "PULL_UP"


def test_migrated_shared_catalog_targets_exist_in_canonical_garmin_fixture():
    fixture_dir = Path(__file__).parent / "fixtures"
    canonical = parse_catalog(
        (fixture_dir / "garmin_native_catalog.json").read_text(encoding="utf-8"),
        (fixture_dir / "garmin_native_catalog.properties").read_text(encoding="utf-8"),
    )
    shared = load_packaged_exercise_catalog()
    for source_name in (
        "Dumbbell Rear Delt Raise", "Tuck Dragon Flag", "Back Squat",
        "Standing Barbell Calf Raise", "Hanging Leg Raise", "Hanging Knee Raise",
        "Dip", "Barbell Bench Press", "Barbell Incline Bench Press",
        "Bent Over Barbell Row", "Incline Dumbbell Curl", "Dumbbell Fly",
        "Dumbbell Bicep Curl", "Dumbbell Bulgarian Split Squat",
    ):
        binding = shared.resolve(source_name).providers["garmin"]
        assert any(
            record.category == binding.category and record.enum == binding.enum
            for record in canonical.records
        ), (source_name, binding.category, binding.enum)


def test_legacy_standard_pull_up_override_stays_named_and_category_canonical():
    assert get_mapping("Pull Up", {}) == {
        "category": "PULL_UP", "name": "PULL_UP", "probability": 100.0
    }


def test_title_only_completed_import_does_not_load_the_exercise_catalog(monkeypatch):
    monkeypatch.setattr(import_module, "CatalogService", lambda: pytest.fail("unexpected catalog load"))

    class Client:
        def __init__(self):
            self.titles = []

        def get_activities_by_date(self, start, end):
            return [{"activityId": 7, "activityType": {"typeKey": "strength_training"}}]

        def set_activity_name(self, activity_id, title):
            self.titles.append((activity_id, title))

    client = Client()
    import_module.push_workout(client, {"date": "2026-07-28", "title": "Title only", "exercises": []})
    assert client.titles == [(7, "Title only")]


@pytest.mark.parametrize("failure", ["cold", "ambiguous"])
def test_catalog_failure_does_not_write_title_or_exercise_sets(monkeypatch, failure):
    class Service:
        def get(self):
            if failure == "cold":
                raise CatalogError("No valid Garmin exercise catalog is available")
            return type("Snapshot", (), {"catalog": GarminCatalog((
                GarminExercise("ROW", "FACE_PULL", "Face Pull"),
                GarminExercise("SUSPENSION", "FACE_PULL", "Suspension Face Pull"),
            ))})()

        def refresh_on_miss(self):
            pytest.fail("conflicts must not refresh")

    monkeypatch.setattr(import_module, "CatalogService", Service)

    class Client:
        title_writes = 0
        exercise_writes = 0

        def get_activities_by_date(self, start, end):
            return [{"activityId": 7, "activityType": {"typeKey": "strength_training"}}]

        def set_activity_name(self, activity_id, title):
            self.title_writes += 1

        def get_activity_exercise_sets(self, activity_id):
            return {"exerciseSets": []}

        def set_activity_exercise_sets(self, activity_id, payload):
            self.exercise_writes += 1

    client = Client()
    with pytest.raises((CatalogError, ValueError)):
        import_module.push_workout(client, {
            "date": "2026-07-28", "title": "Never partially write",
            "exercises": [{"name": "FACE_PULL", "sets": [{"reps": 8, "weight": 0}]}],
        })
    assert (client.title_writes, client.exercise_writes) == (0, 0)


def test_completed_payload_refreshes_unknown_and_rebuilds_existing_mapping_from_one_snapshot(caplog):
    old_catalog = GarminCatalog((
        GarminExercise("ROW", "EXISTING", "Existing Exercise"),
        GarminExercise("PULL_UP", "OLD_TARGET", "Changed Exercise"),
    ))
    new_catalog = GarminCatalog((
        GarminExercise("ROW", "EXISTING", "Existing Exercise"),
        GarminExercise("PULL_UP", "NEW_TARGET", "Changed Exercise"),
        GarminExercise("CORE", "REFRESH_IMPORT", "Refresh Import"),
    ))

    class Service:
        attempts = 0

        def get(self):
            return type("Snapshot", (), {"catalog": old_catalog})()

        def refresh_on_miss(self):
            self.attempts += 1
            return type("Snapshot", (), {"catalog": new_catalog})()

    service = Service()
    workout = StrengthWorkout(
        date="2026-07-28", title=None,
        exercises=[
            StrengthExercise("Changed Exercise", [StrengthSet(reps=8, weight_kg=0)]),
            StrengthExercise("Refresh Import", [StrengthSet(reps=8, weight_kg=0)]),
        ],
    )
    payload = build_exercise_sets_payload(workout, [], catalog_service=service)
    assert [row["setType"] for row in payload] == ["ACTIVE", "REST", "ACTIVE", "REST"]
    assert [row["exercises"] for row in payload if row["setType"] == "ACTIVE"] == [
        [{"category": "PULL_UP", "name": "NEW_TARGET", "probability": 100.0}],
        [{"category": "CORE", "name": "REFRESH_IMPORT", "probability": 100.0}],
    ]
    assert "Sent as UNKNOWN" not in caplog.text
    assert service.attempts == 1


def test_completed_payload_rejects_injected_dictionary_and_service_modes():
    workout = StrengthWorkout(
        date="2026-07-28", title=None,
        exercises=[StrengthExercise("Face Pull", [StrengthSet(reps=8, weight_kg=0)])],
    )
    with pytest.raises(ValueError, match="exactly one Garmin catalog source"):
        build_exercise_sets_payload(
            workout, [], {"FACE PULL": {"category": "ROW", "name": "FACE_PULL"}},
            catalog_service=object(),
        )


def test_slash_human_label_is_not_mistaken_for_a_qualified_identity():
    catalog = GarminCatalog((GarminExercise("STRETCH", "NINETY_NINETY", "90/90 Stretch"),))
    assert get_mapping("90/90 Stretch", native_catalog=catalog) == {
        "category": "STRETCH", "name": "NINETY_NINETY", "probability": 100.0
    }


def test_completed_unknown_after_startup_fetch_warns_once_without_a_second_fetch(caplog, tmp_path):
    fixture_dir = Path(__file__).parent / "fixtures"
    exercise_data = (fixture_dir / "garmin_native_catalog.json").read_text(encoding="utf-8")
    translations = (fixture_dir / "garmin_native_catalog.properties").read_text(encoding="utf-8")
    fetches = []
    service = CatalogService(
        tmp_path / "catalog.json",
        fetcher=lambda: (fetches.append(1) or exercise_data, translations),
    )
    workout = StrengthWorkout(
        date="2026-07-28", title=None,
        exercises=[StrengthExercise("Still Missing", [StrengthSet(reps=8, weight_kg=0)])],
    )
    payload = build_exercise_sets_payload(workout, [], catalog_service=service)
    assert payload[0]["exercises"] == [{"category": "UNKNOWN", "name": None, "probability": 100.0}]
    assert caplog.text.count("Sent as UNKNOWN") == 1
    assert len(fetches) == 1


def test_category_only_compatibility_does_not_infer_other_self_enum_records_as_null():
    catalog = GarminCatalog((
        GarminExercise("TIRE", "TIRE", "Tire"),
        GarminExercise("ROW", "ROW", "Row"),
    ))
    assert get_mapping("TIRE", native_catalog=catalog)["name"] is None
    assert get_mapping("ROW", native_catalog=catalog)["name"] == "ROW"
    wrong_category = GarminCatalog((GarminExercise("ROW", "TIRE", "Tire"),))
    assert get_mapping("TIRE", native_catalog=wrong_category)["name"] == "TIRE"
    assert get_mapping("ROW/TIRE", native_catalog=wrong_category)["name"] == "TIRE"


def test_completed_native_import_surfaces_ambiguity_and_accepts_qualified_identity():
    catalog = GarminCatalog((
        GarminExercise("ROW", "FACE_PULL", "Face Pull"),
        GarminExercise("SUSPENSION", "FACE_PULL", "Suspension Face Pull"),
    ))
    with pytest.raises(ValueError, match="Conflicting Garmin mappings"):
        get_mapping("FACE_PULL", native_catalog=catalog)
    assert get_mapping("SUSPENSION/FACE_PULL", native_catalog=catalog) == {
        "category": "SUSPENSION", "name": "FACE_PULL", "probability": 100.0
    }


def test_unknown_import_keeps_unknown_warning_and_exact_uppercase_fallback(caplog):
    garmin = {"BENCH PRESS": {"category": "BENCH_PRESS", "name": "BARBELL_BENCH_PRESS"}}

    assert get_mapping("Bench Press", garmin) == {
        "category": "BENCH_PRESS",
        "name": "BARBELL_BENCH_PRESS",
        "probability": 100.0,
    }
    assert get_mapping("A New Exercise", {}) == {
        "category": "UNKNOWN",
        "name": None,
        "probability": 100.0,
    }
    assert "Exercise 'A NEW EXERCISE' not found. Sent as UNKNOWN." in caplog.text
    # Import fallback is uppercase exact lookup, not planned-name normalization.
    assert get_mapping("Cable-Face Pull", {"CABLE FACE PULL": {"category": "ROW", "name": "FACE_PULL"}})["category"] == "UNKNOWN"


def test_fitbod_lower_body_aliases_use_garmin_enum_names():
    assert get_mapping("Deadlift", {}) == {
        "category": "DEADLIFT",
        "name": "BARBELL_DEADLIFT",
        "probability": 100.0,
    }
    assert get_mapping("Barbell Hip Thrust", {}) == {
        "category": "HIP_RAISE",
        "name": "BARBELL_HIP_THRUST_WITH_BENCH",
        "probability": 100.0,
    }
    assert get_mapping("Cable Crunch", {}) == {
        "category": "CRUNCH",
        "name": "CABLE_CRUNCH",
        "probability": 100.0,
    }
