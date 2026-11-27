import pytest

from training_sync.domain.exercise_catalog import (
    AmbiguousExerciseError,
    ExerciseCatalog,
    ExerciseIdentity,
    ProviderBinding,
    load_packaged_exercise_catalog,
)
from training_sync.domain.exercise_catalog import (
    load_exercise_catalog as load_shared_exercise_catalog,
)
from training_sync.weightxreps.exercise_mapping import (
    load_exercise_catalog,
    save_exercise_catalog,
)


def test_catalog_uses_stable_key_and_resolves_alias_and_provider_binding():
    catalog = ExerciseCatalog(
        exercises=(
            ExerciseIdentity(
                key="chin_up",
                name="Chin Up",
                aliases=("Dominada supina",),
                providers={"weightxreps": ProviderBinding(name="Chin Up", remote_id=123)},
            ),
        )
    )

    assert catalog.resolve("dominada supina").key == "chin_up"
    assert catalog.resolve_provider("weightxreps", 123).key == "chin_up"


def test_catalog_rejects_normalized_collisions():
    with pytest.raises(ValueError, match="Duplicate exercise alias"):
        ExerciseCatalog(
            exercises=(
                ExerciseIdentity(key="chin_up", name="Chin Up", aliases=("Pull-up",)),
                ExerciseIdentity(key="pull_up", name="Pull Up", aliases=()),
            )
        )


def test_provider_names_and_aliases_are_explicitly_queryable_and_approximate_is_not_exact():
    exercise = ExerciseIdentity(
        key="katana_triceps_extension",
        name="Single-arm cable overhead triceps extension",
        providers={
            "fitbod": ProviderBinding(
                name="Single Arm Overhead Cable Tricep Extension",
                aliases=("Extensión de Tríceps a Una Mano por Encima de la Cabeza en Polea",),
            ),
            "garmin": ProviderBinding(
                name="Cable Overhead Triceps Extension",
                equivalence="approximate",
                category="TRICEPS_EXTENSION",
                enum="CABLE_OVERHEAD_TRICEPS_EXTENSION",
                instructions=("Perform both arms; repetitions and load are per arm.",),
            ),
        },
        execution_condition="Unilateral exercise; a set includes both arms.",
    )
    catalog = ExerciseCatalog((exercise,))

    assert catalog.resolve_provider_name(
        "fitbod", "Extensión de Tríceps a Una Mano por Encima de la Cabeza en Polea"
    ) == exercise
    with pytest.raises(KeyError):
        catalog.resolve_provider_name("garmin", "Cable Overhead Triceps Extension")
    assert catalog.resolve_provider_name(
        "garmin", "Cable Overhead Triceps Extension", include_approximate=True
    ) == exercise
    assert exercise.providers["garmin"].enum == "CABLE_OVERHEAD_TRICEPS_EXTENSION"
    assert exercise.providers["garmin"].instructions


def test_reverse_provider_id_collisions_are_reported_and_approximate_ids_are_excluded():
    catalog = ExerciseCatalog((
        ExerciseIdentity("one", "One", providers={"weightxreps": ProviderBinding("One", remote_id=17)}),
        ExerciseIdentity("two", "Two", providers={"weightxreps": ProviderBinding("Two", remote_id=17)}),
        ExerciseIdentity("approx", "Approx", providers={
            "weightxreps": ProviderBinding("Approx", remote_id=18, equivalence="approximate")
        }),
    ))

    with pytest.raises(AmbiguousExerciseError) as error:
        catalog.resolve_provider("weightxreps", 17)
    assert tuple(item.key for item in error.value.candidates) == ("one", "two")
    with pytest.raises(KeyError):
        catalog.resolve_provider("weightxreps", 18)


def test_provider_name_collisions_are_reported_not_first_matched():
    catalog = ExerciseCatalog(
        (
            ExerciseIdentity("one", "One", providers={"fitbod": ProviderBinding("Same")} ),
            ExerciseIdentity("two", "Two", providers={"fitbod": ProviderBinding("Same")} ),
        )
    )
    with pytest.raises(AmbiguousExerciseError) as error:
        catalog.resolve_provider_name("fitbod", "Same")
    assert tuple(item.key for item in error.value.candidates) == ("one", "two")


def test_packaged_catalog_contains_verified_katana_mapping():
    catalog = load_packaged_exercise_catalog()
    katana = catalog.resolve("Katana unilateral")

    assert katana.key == "katana_triceps_extension"
    assert catalog.resolve("Katana") == katana
    assert catalog.resolve("Single-arm cable overhead triceps extension") == katana
    assert catalog.resolve_provider_name(
        "fitbod", "Single Arm Overhead Cable Tricep Extension"
    ) == katana
    assert catalog.resolve_provider_name(
        "fitbod", "Extensión de Tríceps a Una Mano por Encima de la Cabeza en Polea"
    ) == katana
    garmin = katana.providers["garmin"]
    weightxreps = katana.providers["weightxreps"]
    assert weightxreps.name == "Single-Arm Overhead Cable Triceps Extension"
    assert weightxreps.equivalence == "exact"
    assert weightxreps.verification == "user-confirmed"
    assert weightxreps.remote_id is None
    assert not weightxreps.create_if_missing
    assert garmin.equivalence == "approximate"
    assert garmin.mapping_policy == "authorized_approximation"
    assert garmin.category == "TRICEPS_EXTENSION"
    assert garmin.enum == "CABLE_OVERHEAD_TRICEPS_EXTENSION"
    assert garmin.instructions
    assert katana.execution_condition


def test_packaged_catalog_migrates_skill_equivalences_without_weak_route_changes():
    catalog = load_packaged_exercise_catalog()

    skullcrusher = catalog.resolve_provider_name("fitbod", "Skullcrusher")
    assert skullcrusher.key == "fitbod_skullcrusher"
    assert skullcrusher.providers["garmin"].enum == "LYING_EZ_BAR_TRICEPS_EXTENSION"

    expected_suggestions = {
        "Back Squat": ("BARBELL_BACK_SQUAT", "approximate"),
        "Standing Barbell Calf Raise": ("STANDING_BARBELL_CALF_RAISE", "exact"),
        "Hanging Leg Raise": ("HANGING_LEG_RAISE", "exact"),
        "Hanging Knee Raise": ("HANGING_KNEE_RAISE", "exact"),
        "Barbell Incline Bench Press": ("INCLINE_BARBELL_BENCH_PRESS", "exact"),
        "Bent Over Barbell Row": ("BARBELL_ROW", "approximate"),
        "Dumbbell Bulgarian Split Squat": ("DUMBBELL_BULGARIAN_SPLIT_SQUAT", "exact"),
    }
    for source_name, (target_enum, equivalence) in expected_suggestions.items():
        exercise = catalog.resolve(source_name)
        binding = exercise.providers["garmin"]
        assert binding.enum == target_enum
        assert binding.equivalence == equivalence
        assert binding.mapping_policy is None
        assert binding.verification == "unverified"
        assert "Existing skill workflow default" in binding.provenance

    for source_name in (
        "Pull Up", "Dip", "Barbell Bench Press", "Incline Dumbbell Curl",
        "Dumbbell Fly", "Dumbbell Bicep Curl",
    ):
        identity = catalog.resolve(source_name)
        assert identity == catalog.resolve_provider_name("fitbod", source_name)
        assert identity.providers["garmin"].mapping_policy == "legacy_override"
    assert catalog.resolve("Pull Up").providers["garmin"].category == "PULL_UP"

    for source_name in ("Tuck Dragon Flag", "Dumbbell Rear Delt Raise"):
        exercise = catalog.resolve(source_name)
        binding = exercise.providers["garmin"]
        assert binding.equivalence == "approximate"
        assert binding.mapping_policy is None
        assert binding.enum is not None


def test_profile_substitutions_are_directional_and_do_not_invent_weightxreps_bindings():
    catalog = load_packaged_exercise_catalog()
    nordic = catalog.resolve("Reverse Nordic Curl")
    leg_curl = catalog.resolve("Curl femoral acostado unilateral en polea")
    assert nordic.providers["garmin"].enum == "AIR_SQUAT"
    assert nordic.providers["garmin"].equivalence == "approximate"
    assert nordic.providers["fitbod"].name == "Sissy Squat"
    assert nordic.providers["fitbod"].equivalence == "approximate"
    assert leg_curl.providers["garmin"].enum == "WEIGHTED_LEG_CURL"
    assert leg_curl.providers["garmin"].equivalence == "approximate"
    assert leg_curl.providers["fitbod"].name == "Curl de femorales acostado"
    assert "both legs" in leg_curl.execution_condition
    for exercise in (nordic, leg_curl):
        assert exercise.providers["garmin"].mapping_policy is None
        assert "weightxreps" not in exercise.providers
    with pytest.raises(KeyError):
        catalog.resolve_provider_name("garmin", "Air Squat")
    with pytest.raises(KeyError):
        catalog.resolve_provider_name("garmin", "Weighted Leg Curl")


@pytest.mark.parametrize(("name", "expected_key"), [
    ("Sissy Squat", "reverse_nordic_curl"),
    ("Curl de femorales acostado", "unilateral_lying_cable_leg_curl"),
])
def test_profile_fitbod_substitutions_require_approximate_opt_in(name, expected_key):
    catalog = load_packaged_exercise_catalog()
    with pytest.raises(KeyError):
        catalog.resolve_provider_name("fitbod", name)
    assert catalog.resolve_provider_name("fitbod", name, include_approximate=True).key == expected_key


def test_catalog_rejects_duplicate_stable_keys_even_with_distinct_names():
    with pytest.raises(ValueError, match="Duplicate exercise key 'same_key'"):
        ExerciseCatalog(
            (
                ExerciseIdentity("same_key", "First name"),
                ExerciseIdentity("same_key", "Second name"),
            )
        )


def test_mapping_policy_is_explicit_and_rejects_unknown_values(tmp_path):
    path = tmp_path / "catalog.toml"
    path.write_text(
        '[[exercises]]\nkey = "x"\nname = "X"\n'
        '[exercises.providers.garmin]\nname = "X"\nmapping_policy = "guess"\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="mapping_policy must be"):
        load_shared_exercise_catalog(path)


def test_shared_catalog_rejects_unknown_provider_field_with_context(tmp_path):
    path = tmp_path / "catalog.toml"
    path.write_text(
        '[[exercises]]\nkey = "x"\nname = "X"\n'
        '[exercises.providers.fitbod]\nname = "F"\nequivalnce = "exact"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="exercise 'x' provider 'fitbod'.*unknown field 'equivalnce'"):
        load_shared_exercise_catalog(path)


def test_shared_catalog_rejects_invalid_equivalence_from_toml(tmp_path):
    path = tmp_path / "catalog.toml"
    path.write_text(
        '[[exercises]]\nkey = "x"\nname = "X"\n'
        '[exercises.providers.fitbod]\nname = "X"\nequivalence = "similar"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="exercise 'x' provider 'fitbod'.*equivalence must be 'exact' or 'approximate'"):
        load_shared_exercise_catalog(path)


def test_legacy_override_rejects_approximate_equivalence():
    with pytest.raises(ValueError, match="legacy_override requires exact equivalence"):
        ProviderBinding(
            "Target", equivalence="approximate", category="ROW", enum="TARGET",
            mapping_policy="legacy_override",
        )


def test_shared_catalog_requires_exercises_array(tmp_path):
    path = tmp_path / "catalog.toml"
    path.write_text('version = 1\n', encoding="utf-8")
    with pytest.raises(ValueError, match="requires an 'exercises' array"):
        load_shared_exercise_catalog(path)


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        ('[[exercises]]\nkey = "x"\nname = "X"\naliases = "Wrong"\n', "aliases must be an array of nonblank strings"),
        ('[[exercises]]\nkey = "x"\nname = "X"\naliases = [" "]\n', "aliases must be an array of nonblank strings"),
        ('[[exercises]]\nkey = "x"\nname = "X"\n[exercises.providers.fitbod]\nname = "F"\ninstructions = "both arms"\n', "instructions must be an array of nonblank strings"),
        ('[[exercises]]\nkey = "x"\nname = "X"\n[exercises.providers.fitbod]\nname = "F"\nremote_id = "123"\n', "remote_id must be an integer"),
        ('[[exercises]]\nkey = " "\nname = "X"\n', "key must be a nonblank string"),
        ('[[exercises]]\nkey = "x"\nname = " "\n', "name must be a nonblank string"),
        ('[[exercises]]\nkey = "x"\nname = "X"\nprovenance = "source"\n', "provenance must be an array of nonblank strings"),
        ('[[exercises]]\nkey = "x"\nname = "X"\nverification = 2\n', "verification must be a string"),
        ('[[exercises]]\nkey = "x"\nname = "X"\nexecution_condition = 2\n', "execution_condition must be a string"),
        ('[[exercises]]\nkey = "x"\nname = "X"\nproviders = "Fitbod"\n', "providers must be a table"),
        ('[[exercises]]\nkey = "x"\nname = "X"\n[exercises.providers]\nfitbod = "broken"\n', "provider \'fitbod\' must be a table"),
        ('[[exercises]]\nkey = "x"\nname = "X"\n[exercises.providers.fitbod]\nname = "F"\ncreate_if_missing = "yes"\n', "create_if_missing must be a boolean"),
        ('[[exercises]]\nkey = "x"\nname = "X"\n[exercises.providers.fitbod]\nname = "F"\ncategory = 1\n', "category must be a string"),
    ],
)
def test_shared_catalog_rejects_malformed_toml_without_mutation(tmp_path, toml, message):
    path = tmp_path / "catalog.toml"
    path.write_text(toml, encoding="utf-8")
    original = path.read_bytes()

    with pytest.raises(ValueError, match=message):
        load_shared_exercise_catalog(path)

    assert path.read_bytes() == original


def test_legacy_read_is_non_mutating_and_explicit_save_backs_up_and_reads_back(tmp_path):
    path = tmp_path / "weightxreps-exercises.toml"
    original = '[[exercises]]\nweightxreps_name = "Chin Up"\nweightxreps_id = 123\naliases = ["Pull Up"]\n'
    path.write_text(original, encoding="utf-8")

    catalog = load_exercise_catalog(path)
    assert path.read_text(encoding="utf-8") == original

    save_exercise_catalog(path, catalog)
    assert len(list(tmp_path.glob("weightxreps-exercises.toml.*.bak"))) == 1
    assert load_exercise_catalog(path).resolve("pull up").key == "chin_up"
