import pytest

import training_sync.garmin.exercise_mapping as mapping_module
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
from training_sync.garmin.exercise_mapping import (
    FITBOD_CUSTOM_MAP,
    get_mapping,
    load_garmin_dict,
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
    garmin = load_garmin_dict()
    catalog = load_packaged_exercise_catalog()
    for exercise in catalog.exercises:
        binding = exercise.providers.get("garmin")
        if binding is not None and binding.mapping_policy is None:
            mapping = get_mapping(binding.name, garmin)
            assert (mapping["category"], mapping["name"]) == (binding.category, binding.enum), binding.name
    assert get_mapping("Pull Up", garmin)["category"] == "PULL_UP"


def test_migrated_skill_targets_exist_in_packaged_garmin_catalog():
    garmin = load_garmin_dict()
    catalog = load_packaged_exercise_catalog()
    for source_name in (
        "Dumbbell Rear Delt Raise",
        "Tuck Dragon Flag",
        "Back Squat",
        "Standing Barbell Calf Raise",
        "Hanging Leg Raise",
        "Hanging Knee Raise",
        "Dip",
        "Barbell Bench Press",
        "Barbell Incline Bench Press",
        "Bent Over Barbell Row",
        "Incline Dumbbell Curl",
        "Dumbbell Fly",
        "Dumbbell Bicep Curl",
        "Dumbbell Bulgarian Split Squat",
    ):
        binding = catalog.resolve(source_name).providers["garmin"]
        assert garmin[binding.enum]["category"] == binding.category
    # The explicit legacy Pull Up override intentionally differs from Garmin's
    # generic suspension entry; confirm it was not duplicated by the migration.
    assert catalog.resolve("Pull Up").providers["garmin"].category == "PULL_UP"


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
