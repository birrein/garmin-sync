import pytest

from training_sync.domain.exercise_catalog import (
    ExerciseCatalog,
    ExerciseIdentity,
    ProviderBinding,
)
from training_sync.weightxreps import exercise_resolution
from training_sync.weightxreps.exercise_mapping import (
    DuplicateExerciseAliasError,
    ExerciseMapping,
    load_exercise_mappings,
)
from training_sync.weightxreps.exercise_resolution import (
    ExerciseResolutionRequired,
    resolve_exercise_ids,
)


def test_load_exercise_mappings_reads_aliases_from_toml(tmp_path):
    mapping_path = tmp_path / "weightxreps-exercises.toml"
    mapping_path.write_text(
        """[[exercises]]
weightxreps_name = "Barbell Hip Thrust"
weightxreps_id = 157721
create_if_missing = true
aliases = [
  "Hip Thrust",
  "Barbell Hip Thrust with Bench",
]
""",
        encoding="utf-8",
    )

    mappings = load_exercise_mappings(mapping_path)

    assert mappings[0].weightxreps_name == "Barbell Hip Thrust"
    assert mappings[0].weightxreps_id == 157721
    assert mappings[0].create_if_missing is True
    assert mappings[0].aliases == [
        "Hip Thrust",
        "Barbell Hip Thrust with Bench",
    ]


def test_missing_exercise_mapping_file_loads_empty_list(tmp_path):
    assert load_exercise_mappings(tmp_path / "missing.toml") == []


def test_duplicate_alias_fails_with_both_targets(tmp_path):
    mapping_path = tmp_path / "weightxreps-exercises.toml"
    mapping_path.write_text(
        """[[exercises]]
weightxreps_name = "Barbell Hip Thrust"
weightxreps_id = 157721
aliases = ["Hip Thrust"]

[[exercises]]
weightxreps_name = "Hip Thrust Machine"
weightxreps_id = 157700
aliases = ["Hip Thrust"]
""",
        encoding="utf-8",
    )

    with pytest.raises(DuplicateExerciseAliasError) as exc:
        load_exercise_mappings(mapping_path)

    assert exc.value.alias == "hip thrust"
    assert exc.value.targets == ["Barbell Hip Thrust", "Hip Thrust Machine"]


def test_duplicate_canonical_name_fails_with_both_targets(tmp_path):
    mapping_path = tmp_path / "weightxreps-exercises.toml"
    mapping_path.write_text(
        """[[exercises]]
weightxreps_name = "Hip Thrust"
weightxreps_id = 1

[[exercises]]
weightxreps_name = "Hip Thrust"
weightxreps_id = 2
""",
        encoding="utf-8",
    )

    with pytest.raises(DuplicateExerciseAliasError) as exc:
        load_exercise_mappings(mapping_path)

    assert exc.value.alias == "hip thrust"
    assert exc.value.targets == ["Hip Thrust (id=1)", "Hip Thrust (id=2)"]


def test_resolve_exercise_ids_uses_local_alias_before_remote_names(tmp_path):
    mapping_path = tmp_path / "weightxreps-exercises.toml"
    mapping_path.write_text(
        """[[exercises]]
weightxreps_name = "Barbell Hip Thrust"
weightxreps_id = 157721
aliases = ["Hip Thrust"]
""",
        encoding="utf-8",
    )
    mappings = load_exercise_mappings(mapping_path)

    resolved = resolve_exercise_ids(
        date="2026-06-20",
        exercise_names=["Hip Thrust"],
        local_mappings=mappings,
        remote_exercise_ids={"Barbell Hip Thrust": 157721, "Hip Thrust": 999999},
    )

    assert resolved == {"Hip Thrust": 157721}


def test_resolve_exercise_ids_raises_structured_payload_for_unknown_name():
    with pytest.raises(ExerciseResolutionRequired) as exc:
        resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=["Barbell Hip Thrust with Bench"],
            local_mappings=[],
            remote_exercise_ids={"Barbell Hip Thrust": 157721},
        )

    assert exc.value.payload() == {
        "status": "exercise_resolution_required",
        "date": "2026-06-20",
        "catalog_source": "unknown",
        "unresolved": [
            {
                "incoming_exercise": "Barbell Hip Thrust with Bench",
                "normalized_name": "barbell hip thrust with bench",
                "reason": "no_local_mapping",
                "candidates": [
                    {
                        "weightxreps_id": 157721,
                        "weightxreps_name": "Barbell Hip Thrust",
                        "match_reason": "similar_name",
                    }
                ],
                "allowed_actions": [
                    "map_to_existing",
                    "create_new",
                    "skip_workout",
                ],
            }
        ],
        "suggested_agent_question": (
            "How should I resolve 'Barbell Hip Thrust with Bench': map it to an "
            "existing candidate, create it as a new Weight x Reps exercise, or skip this sync?"
        ),
    }


def test_exact_shared_weightxreps_binding_resolves_provider_alias(monkeypatch):
    catalog = ExerciseCatalog(
        exercises=(
            ExerciseIdentity(
                key="fixture_lift",
                name="Fixture Lift",
                providers={
                    "weightxreps": ProviderBinding(
                        name="Remote Fixture Lift",
                        aliases=("Fixture WxR Alias",),
                        verification="verified",
                    )
                },
            ),
        )
    )
    monkeypatch.setattr(
        exercise_resolution,
        "load_packaged_exercise_catalog",
        lambda: catalog,
        raising=False,
    )

    resolved = resolve_exercise_ids(
        date="2026-06-20",
        exercise_names=["Fixture WxR Alias"],
        local_mappings=[],
        remote_exercise_ids={"Remote Fixture Lift": 77},
    )

    assert resolved == {"Fixture WxR Alias": 77}


def test_local_mapping_precedes_competing_verified_shared_alias(monkeypatch):
    catalog = ExerciseCatalog(
        exercises=(
            ExerciseIdentity(
                key="fixture_lift",
                name="Fixture Lift",
                providers={
                    "fitbod": ProviderBinding(
                        name="Fixture Alias",
                        verification="verified",
                    ),
                    "weightxreps": ProviderBinding(
                        name="Remote Fixture Lift",
                        verification="verified",
                    ),
                },
            ),
        )
    )
    monkeypatch.setattr(
        exercise_resolution,
        "load_packaged_exercise_catalog",
        lambda: catalog,
        raising=False,
    )

    resolved = resolve_exercise_ids(
        date="2026-06-20",
        exercise_names=["Fixture Alias"],
        local_mappings=[
            ExerciseMapping(
                weightxreps_name="Local Override",
                weightxreps_id=88,
                aliases=["Fixture Alias"],
            )
        ],
        remote_exercise_ids={"Local Override": 88, "Remote Fixture Lift": 77},
    )

    assert resolved == {"Fixture Alias": 88}


def test_approximate_shared_binding_does_not_infer_weightxreps_identity(monkeypatch):
    catalog = ExerciseCatalog(
        exercises=(
            ExerciseIdentity(
                key="generic_press",
                name="Generic Press",
                providers={
                    "fitbod": ProviderBinding(
                        name="Unilateral Press",
                        equivalence="approximate",
                        verification="verified",
                    ),
                    "weightxreps": ProviderBinding(
                        name="Generic Press",
                        verification="verified",
                    ),
                },
            ),
        )
    )
    monkeypatch.setattr(
        exercise_resolution,
        "load_packaged_exercise_catalog",
        lambda: catalog,
        raising=False,
    )

    with pytest.raises(ExerciseResolutionRequired) as exc:
        resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=["Unilateral Press"],
            local_mappings=[],
            remote_exercise_ids={"Generic Press": 77},
        )

    assert exc.value.unresolved[0].reason == "no_local_mapping"


def _inject_shared_catalog(monkeypatch, *exercises):
    catalog = ExerciseCatalog(exercises=tuple(exercises))
    monkeypatch.setattr(
        exercise_resolution,
        "load_packaged_exercise_catalog",
        lambda: catalog,
        raising=False,
    )
    return catalog


@pytest.mark.parametrize(
    ("exception_type", "message"),
    [(FileNotFoundError, "catalog missing"), (ValueError, "catalog malformed")],
)
def test_shared_catalog_load_failure_is_visible_for_unresolved_names(
    monkeypatch,
    exception_type,
    message,
):
    def fail_loading():
        raise exception_type(message)

    monkeypatch.setattr(
        exercise_resolution,
        "load_packaged_exercise_catalog",
        fail_loading,
    )

    with pytest.raises(exception_type, match=message):
        resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=["Unknown Lift"],
            local_mappings=[],
            remote_exercise_ids={},
        )


@pytest.mark.parametrize(
    ("exercise_names", "local_mappings", "remote_ids", "expected"),
    [
        (
            ["Local Alias"],
            [ExerciseMapping("Local Lift", 301, ["Local Alias"])],
            {"Local Lift": 301},
            {"Local Alias": 301},
        ),
        (
            ["Remote Lift"],
            [],
            {"Remote Lift": 302},
            {"Remote Lift": 302},
        ),
    ],
)
def test_packaged_catalog_is_not_loaded_for_local_or_direct_remote_matches(
    monkeypatch,
    exercise_names,
    local_mappings,
    remote_ids,
    expected,
):
    def fail_loading():
        raise AssertionError("shared catalog should be loaded lazily")

    monkeypatch.setattr(
        exercise_resolution,
        "load_packaged_exercise_catalog",
        fail_loading,
    )

    assert resolve_exercise_ids(
        date="2026-06-20",
        exercise_names=exercise_names,
        local_mappings=local_mappings,
        remote_exercise_ids=remote_ids,
    ) == expected


def test_missing_shared_target_stays_unresolved_with_target_suggestions(monkeypatch):
    _inject_shared_catalog(
        monkeypatch,
        ExerciseIdentity(
            key="fixture_lift",
            name="Fixture Lift",
            providers={
                "fitbod": ProviderBinding(
                    name="Fixture Source",
                    verification="verified",
                ),
                "weightxreps": ProviderBinding(
                    name="Remote Target Lift",
                    verification="verified",
                ),
            },
        ),
    )

    with pytest.raises(ExerciseResolutionRequired) as exc:
        resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=["Fixture Source"],
            local_mappings=[],
            remote_exercise_ids={"Remote Target Lift Variation": 303},
        )

    unresolved = exc.value.unresolved[0]
    assert unresolved.reason == "no_local_mapping"
    assert [candidate.payload() for candidate in unresolved.candidates] == [
        {
            "weightxreps_id": 303,
            "weightxreps_name": "Remote Target Lift Variation",
            "match_reason": "similar_name",
        }
    ]


def test_resolves_fitbod_english_and_spanish_aliases_to_verified_weightxreps_binding(
    monkeypatch,
):
    _inject_shared_catalog(
        monkeypatch,
        ExerciseIdentity(
            key="fixture_lift",
            name="Global Fixture Lift",
            providers={
                "fitbod": ProviderBinding(
                    name="Fixture Lift EN",
                    aliases=("Fixture Lift ES",),
                    verification="verified",
                ),
                "weightxreps": ProviderBinding(
                    name="Different Remote Name",
                    verification="verified",
                ),
            },
        ),
    )

    for source_name in ("Fixture Lift EN", "Fixture Lift ES"):
        assert resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=[source_name],
            local_mappings=[],
            remote_exercise_ids={"Different Remote Name": 91},
        ) == {source_name: 91}


def test_resolves_global_catalog_alias_to_verified_weightxreps_binding(monkeypatch):
    _inject_shared_catalog(
        monkeypatch,
        ExerciseIdentity(
            key="fixture_lift",
            name="Global Fixture Lift",
            aliases=("Global Fixture Alias",),
            providers={
                "weightxreps": ProviderBinding(
                    name="Different Remote Name",
                    verification="verified",
                ),
            },
        ),
    )

    assert resolve_exercise_ids(
        date="2026-06-20",
        exercise_names=["Global Fixture Alias"],
        local_mappings=[],
        remote_exercise_ids={"Different Remote Name": 92},
    ) == {"Global Fixture Alias": 92}


def test_approximate_source_binding_is_not_used_for_shared_resolution(monkeypatch):
    _inject_shared_catalog(
        monkeypatch,
        ExerciseIdentity(
            key="fixture_lift",
            name="Global Fixture Lift",
            providers={
                "fitbod": ProviderBinding(
                    name="Approximate Source",
                    equivalence="approximate",
                ),
                "weightxreps": ProviderBinding(
                    name="Different Remote Name",
                    verification="verified",
                ),
            },
        ),
    )

    with pytest.raises(ExerciseResolutionRequired):
        resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=["Approximate Source"],
            local_mappings=[],
            remote_exercise_ids={"Different Remote Name": 93},
        )


def test_approximate_weightxreps_target_is_not_used_for_shared_resolution(monkeypatch):
    _inject_shared_catalog(
        monkeypatch,
        ExerciseIdentity(
            key="fixture_lift",
            name="Global Fixture Lift",
            providers={
                "fitbod": ProviderBinding(
                    name="Exact Source",
                    verification="verified",
                ),
                "weightxreps": ProviderBinding(
                    name="Different Remote Name",
                    equivalence="approximate",
                    verification="verified",
                ),
            },
        ),
    )

    with pytest.raises(ExerciseResolutionRequired):
        resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=["Exact Source"],
            local_mappings=[],
            remote_exercise_ids={"Different Remote Name": 94},
        )


def test_unverified_weightxreps_binding_is_not_used_for_shared_resolution(monkeypatch):
    _inject_shared_catalog(
        monkeypatch,
        ExerciseIdentity(
            key="fixture_lift",
            name="Global Fixture Lift",
            aliases=("Global Fixture Alias",),
            providers={
                "fitbod": ProviderBinding(
                    name="Unverified Source",
                    aliases=("Unverified Source Alias",),
                    verification="unverified",
                ),
                "weightxreps": ProviderBinding(
                    name="Different Remote Name",
                    verification="verified",
                ),
            },
        ),
    )

    with pytest.raises(ExerciseResolutionRequired):
        resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=["Unverified Source Alias"],
            local_mappings=[],
            remote_exercise_ids={"Different Remote Name": 95},
        )

    assert resolve_exercise_ids(
        date="2026-06-20",
        exercise_names=["Global Fixture Alias"],
        local_mappings=[],
        remote_exercise_ids={"Different Remote Name": 95},
    ) == {"Global Fixture Alias": 95}


def test_conflicting_shared_source_bindings_remain_unresolved(monkeypatch):
    _inject_shared_catalog(
        monkeypatch,
        ExerciseIdentity(
            key="first_lift",
            name="First Lift",
            aliases=("Conflicting Source",),
            providers={
                "weightxreps": ProviderBinding(
                    name="First Remote Name",
                    verification="verified",
                ),
            },
        ),
        ExerciseIdentity(
            key="second_lift",
            name="Second Lift",
            providers={
                "garmin": ProviderBinding(
                    name="Conflicting Source",
                    verification="verified",
                ),
                "weightxreps": ProviderBinding(
                    name="Second Remote Name",
                    verification="verified",
                ),
            },
        ),
    )

    with pytest.raises(ExerciseResolutionRequired) as exc:
        resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=["Conflicting Source"],
            local_mappings=[],
            remote_exercise_ids={"First Remote Name": 96, "Second Remote Name": 97},
        )

    assert exc.value.unresolved[0].reason == "ambiguous_shared_binding"
    assert exc.value.unresolved[0].shared_identity_candidates == [
        "first_lift",
        "second_lift",
    ]
    assert exc.value.payload()["unresolved"][0]["shared_identity_candidates"] == [
        "first_lift", "second_lift"
    ]
    assert {
        (candidate.weightxreps_id, candidate.weightxreps_name)
        for candidate in exc.value.unresolved[0].candidates
    } == {
        (96, "First Remote Name"),
        (97, "Second Remote Name"),
    }


def test_packaged_katana_resolves_verified_weightxreps_name_without_personal_id():
    target = "Single-Arm Overhead Cable Triceps Extension"
    source_names = [
        "Katana unilateral", "Katana",
        "Single Arm Overhead Cable Tricep Extension",
        "Extensión de Tríceps a Una Mano por Encima de la Cabeza en Polea",
    ]
    assert resolve_exercise_ids(
        date="2026-06-20", exercise_names=source_names,
        local_mappings=[], remote_exercise_ids={target: 123},
    ) == dict.fromkeys(source_names, 123)
    with pytest.raises(ExerciseResolutionRequired):
        resolve_exercise_ids(
            date="2026-06-20", exercise_names=["Cable Overhead Triceps Extension"],
            local_mappings=[], remote_exercise_ids={target: 123},
        )


def test_catalog_identity_without_weightxreps_binding_stays_unresolved(monkeypatch):
    _inject_shared_catalog(
        monkeypatch,
        ExerciseIdentity(
            key="fixture_lift",
            name="Global Fixture Lift",
            aliases=("Global Fixture Alias",),
            providers={"fitbod": ProviderBinding(name="Fixture Lift")},
        ),
    )

    with pytest.raises(ExerciseResolutionRequired):
        resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=["Global Fixture Alias"],
            local_mappings=[],
            remote_exercise_ids={"Similar Remote Name": 98},
        )


@pytest.mark.parametrize("verification", ["verified", "user-confirmed"])
def test_explicit_positive_weightxreps_verification_states_resolve(
    monkeypatch,
    verification,
):
    _inject_shared_catalog(
        monkeypatch,
        ExerciseIdentity(
            key="verified_lift",
            name="Verified Lift",
            providers={
                "fitbod": ProviderBinding(
                    name="Verified Source",
                    verification="verified",
                ),
                "weightxreps": ProviderBinding(
                    name="Remote Verified Lift",
                    verification=verification,
                ),
            },
        ),
    )

    assert resolve_exercise_ids(
        date="2026-06-20",
        exercise_names=["Verified Source"],
        local_mappings=[],
        remote_exercise_ids={"Remote Verified Lift": 201},
    ) == {"Verified Source": 201}


@pytest.mark.parametrize("verification", [None, "unverified", "not independently re-verified"])
def test_unverified_target_does_not_authorize_shared_route(monkeypatch, verification):
    _inject_shared_catalog(
        monkeypatch,
        ExerciseIdentity(
            key="unverified_lift",
            name="Unverified Lift",
            providers={
                "fitbod": ProviderBinding(name="Unverified Source", verification="verified"),
                "weightxreps": ProviderBinding(
                    name="Remote Unverified Lift",
                    verification=verification,
                ),
            },
        ),
    )

    with pytest.raises(ExerciseResolutionRequired) as exc:
        resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=["Unverified Source"],
            local_mappings=[],
            remote_exercise_ids={"Remote Unverified Lift": 202},
        )
    unresolved = exc.value.payload()["unresolved"][0]
    assert unresolved["reason"] == "no_local_mapping"
    assert "shared_identity_candidates" not in unresolved


def test_conflicting_normalized_remote_target_names_remain_unresolved(monkeypatch):
    _inject_shared_catalog(
        monkeypatch,
        ExerciseIdentity(
            key="collision_lift",
            name="Collision Lift",
            providers={
                "fitbod": ProviderBinding(
                    name="Collision Source",
                    verification="verified",
                ),
                "weightxreps": ProviderBinding(
                    name="Remote Lift",
                    verification="verified",
                ),
            },
        ),
    )

    with pytest.raises(ExerciseResolutionRequired) as exc:
        resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=["Collision Source"],
            local_mappings=[],
            remote_exercise_ids={"Remote Lift": 203, "Remote-Lift": 204},
        )

    assert exc.value.unresolved[0].reason == "ambiguous_shared_binding"


def test_resolution_payload_includes_catalog_source():
    with pytest.raises(ExerciseResolutionRequired) as exc:
        resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=["Unknown Lift"],
            local_mappings=[],
            remote_exercise_ids={},
            catalog_source="partial_jeditor",
        )

    assert exc.value.payload()["catalog_source"] == "partial_jeditor"


def test_mapped_id_resolves_under_partial_jeditor_when_remote_ids_are_empty():
    mappings = [
        ExerciseMapping(
            weightxreps_name="Barbell Hip Thrust",
            weightxreps_id=157721,
            aliases=["Hip Thrust"],
        )
    ]

    resolved = resolve_exercise_ids(
        date="2026-06-20",
        exercise_names=["Hip Thrust"],
        local_mappings=mappings,
        remote_exercise_ids={},
        catalog_source="partial_jeditor",
    )

    assert resolved == {"Hip Thrust": 157721}


def test_mapped_id_missing_from_full_remote_catalog_requires_refresh():
    mappings = [
        ExerciseMapping(
            weightxreps_name="Barbell Hip Thrust",
            weightxreps_id=157721,
            aliases=["Hip Thrust"],
        )
    ]

    with pytest.raises(ExerciseResolutionRequired) as exc:
        resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=["Hip Thrust"],
            local_mappings=mappings,
            remote_exercise_ids={"Hip Thrust Machine": 157700},
            catalog_source="full_catalog",
        )

    payload = exc.value.payload()
    unresolved = payload["unresolved"][0]
    assert unresolved["reason"] == "mapped_id_not_in_remote_catalog"
    assert unresolved["mapped_weightxreps_id"] == 157721
    assert unresolved["mapped_weightxreps_name"] == "Barbell Hip Thrust"
    assert unresolved["candidates"] == [
        {
            "weightxreps_id": 157700,
            "weightxreps_name": "Hip Thrust Machine",
            "match_reason": "similar_name",
        }
    ]


def test_mapping_without_id_resolves_by_canonical_remote_name():
    mappings = [
        ExerciseMapping(
            weightxreps_name="Barbell Hip Thrust",
            weightxreps_id=None,
            aliases=["Hip Thrust"],
        )
    ]

    resolved = resolve_exercise_ids(
        date="2026-06-20",
        exercise_names=["Hip Thrust"],
        local_mappings=mappings,
        remote_exercise_ids={"Barbell Hip Thrust": 157721},
    )

    assert resolved == {"Hip Thrust": 157721}


def test_create_if_missing_returns_new_exercise_marker_with_full_catalog():
    mappings = [
        ExerciseMapping(
            weightxreps_name="New Exercise Name",
            weightxreps_id=None,
            aliases=["New Exercise Name"],
            create_if_missing=True,
        )
    ]

    resolved = resolve_exercise_ids(
        date="2026-06-20",
        exercise_names=["New Exercise Name"],
        local_mappings=mappings,
        remote_exercise_ids={},
        catalog_source="full_catalog",
    )

    assert resolved == {"New Exercise Name": None}


def test_create_if_missing_requires_full_catalog():
    mappings = [
        ExerciseMapping(
            weightxreps_name="New Exercise Name",
            weightxreps_id=None,
            aliases=["New Exercise Name"],
            create_if_missing=True,
        )
    ]

    with pytest.raises(ExerciseResolutionRequired) as exc:
        resolve_exercise_ids(
            date="2026-06-20",
            exercise_names=["New Exercise Name"],
            local_mappings=mappings,
            remote_exercise_ids={},
            catalog_source="partial_jeditor",
        )

    payload = exc.value.payload()
    assert payload["catalog_source"] == "partial_jeditor"
    assert payload["unresolved"][0]["reason"] == "create_requires_full_catalog"


def test_create_if_missing_with_existing_id_resolves_to_id():
    mappings = [
        ExerciseMapping(
            weightxreps_name="New Exercise Name",
            weightxreps_id=157721,
            aliases=["New Exercise Name"],
            create_if_missing=True,
        )
    ]

    resolved = resolve_exercise_ids(
        date="2026-06-20",
        exercise_names=["New Exercise Name"],
        local_mappings=mappings,
        remote_exercise_ids={"New Exercise Name": 157721},
    )

    assert resolved == {"New Exercise Name": 157721}


def test_create_if_missing_with_existing_canonical_name_resolves_to_remote_id():
    mappings = [
        ExerciseMapping(
            weightxreps_name="New Exercise Name",
            weightxreps_id=None,
            aliases=["New Exercise Alias"],
            create_if_missing=True,
        )
    ]

    resolved = resolve_exercise_ids(
        date="2026-06-20",
        exercise_names=["New Exercise Alias"],
        local_mappings=mappings,
        remote_exercise_ids={"New Exercise Name": 157721},
    )

    assert resolved == {"New Exercise Alias": 157721}
