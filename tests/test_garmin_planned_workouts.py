import json
from pathlib import Path

import pytest

import training_sync.garmin.planned_workouts as planned_module
from training_sync.domain.exercise_catalog import (
    ExerciseCatalog,
    ExerciseIdentity,
    ProviderBinding,
)
from training_sync.domain.planned_workout import planned_workout_from_dict
from training_sync.garmin.native_catalog import GarminCatalog, GarminExercise
from training_sync.garmin.planned_workouts import (
    ExerciseResolutionConflictError,
    ExerciseResolutionError,
    ProviderStepLimitError,
    project_planned_workout,
)
from training_sync.garmin.workout_steps import (
    WorkoutStepDecodeError,
    decode_workout_steps,
)
from training_sync.renderers.planned_workout import render_planned_workout

FIXTURES = Path(__file__).parent / "fixtures" / "garmin"


def garmin_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def strength_plan(exercises, *, warmup=None):
    plan = {
        "schema_version": 1,
        "key": "strength-sequence",
        "name": "Strength Sequence",
        "sport": "strength_training",
        "exercises": exercises,
    }
    if warmup is not None:
        plan["warmup"] = warmup
    return plan


def set_with_load(reps, kg, basis="total"):
    return {"reps": reps, "load": {"kind": "mass", "kg": kg, "basis": basis}}


def active_steps(projection):
    return [step for step in projection.steps if step["stepType"]["stepTypeKey"] != "rest"]


def decoder_step(*, rest=False, manual=False, order=1):
    if rest:
        condition = "lap.button" if manual else "time"
        value = None if manual else 75
        unit = None if manual else "seconds"
        description = "Manual rest" if manual else "Rest 75 seconds"
        step_type = "rest"
    else:
        condition = "reps"
        value = 9
        unit = "repetitions"
        description = "Dips; bodyweight; 9 reps"
        step_type = "interval"
    return {
        "type": "ExecutableStepDTO",
        "stepOrder": order,
        "childStepId": None,
        "stepType": {"stepTypeKey": step_type},
        "description": description,
        "endCondition": {"conditionTypeKey": condition},
        "endConditionValue": value,
        "preferredEndConditionUnit": unit,
        "category": "PRESS" if not rest else None,
        "exerciseName": "DIPS" if not rest else None,
        "repetitionCount": 9 if not rest else None,
        "weightValue": None,
        "weightUnit": None,
        "weightBasis": None,
        "loadKind": "bodyweight" if not rest else None,
    }


def grouped_fixture(iterations, *, skip_last_rest=False, nested=False, manual_rest=False):
    children = [decoder_step(order=2), decoder_step(rest=True, manual=manual_rest, order=3)]
    if nested:
        children[0] = {
            "type": "RepeatGroupDTO",
            "stepOrder": 2,
            "childStepId": 201,
            "numberOfIterations": 2,
            "endCondition": {"conditionTypeKey": "iterations"},
            "endConditionValue": 2,
            "skipLastRestStep": False,
            "workoutSteps": [decoder_step(order=4)],
        }
    group = {
        "type": "RepeatGroupDTO",
        "stepOrder": 1,
        "childStepId": 101,
        "numberOfIterations": iterations,
        "endCondition": {"conditionTypeKey": "iterations"},
        "endConditionValue": iterations,
        "skipLastRestStep": skip_last_rest,
        "workoutSteps": children,
    }
    return {
        "workoutSegments": [
            {"segmentOrder": 1, "workoutSteps": [group]}
        ]
    }


def test_direct_native_resolver_loads_default_operation_catalog(monkeypatch):
    catalog = GarminCatalog((GarminExercise("PULL_UP", "LAT_PULLDOWN", "Lat Pull-down"),))

    class Service:
        def get(self):
            return type("Snapshot", (), {"catalog": catalog})()

        def refresh_on_miss(self):
            pytest.fail("known direct resolution refreshed the catalog")

    monkeypatch.setattr(planned_module, "CatalogService", Service)
    assert planned_module.resolve_garmin_exercise("Lat Pulldown").mapping == {
        "category": "PULL_UP", "name": "LAT_PULLDOWN"
    }


def test_direct_resolver_rejects_dictionary_and_native_catalog_together():
    native = GarminCatalog((GarminExercise("ROW", "FACE_PULL", "Face Pull"),))
    with pytest.raises(ValueError, match="exactly one Garmin catalog source"):
        planned_module.resolve_garmin_exercise(
            "Face Pull", garmin_dict={}, native_catalog=native
        )


def test_projection_rejects_dictionary_and_service_catalog_sources_together():
    plan = planned_workout_from_dict(strength_plan([
        {"name": "Injected Exercise", "sets": [set_with_load(8, 20)],
         "rest_after_exercise": {"until": "time", "seconds": 60}},
    ]))

    class Service:
        def get(self):
            pytest.fail("conflicting injected catalog service must be rejected before use")

    with pytest.raises(ValueError, match="exactly one Garmin catalog source"):
        project_planned_workout(
            plan,
            garmin_dict={"INJECTED EXERCISE": {"category": "ROW", "name": "INJECTED"}},
            catalog_service=Service(),
        )


def test_projection_conflict_is_detected_before_refresh_for_an_earlier_unknown():
    catalog = GarminCatalog((
        GarminExercise("SHRUG", "UPRIGHT_ROW", "Upright Row"),
        GarminExercise("BANDED_EXERCISES", "UPRIGHT_ROW", "Banded Upright Row"),
    ))

    class Service:
        attempts = 0

        def get(self):
            return type("Snapshot", (), {"catalog": catalog})()

        def refresh_on_miss(self):
            self.attempts += 1
            return type("Snapshot", (), {"catalog": catalog})()

    service = Service()
    plan = planned_workout_from_dict(strength_plan([
        {"name": "Missing First", "sets": [set_with_load(8, 20)],
         "rest_after_exercise": {"until": "time", "seconds": 60}},
        {"name": "UPRIGHT_ROW", "sets": [set_with_load(8, 20)],
         "rest_after_exercise": {"until": "time", "seconds": 60}},
    ]))
    with pytest.raises(ExerciseResolutionConflictError):
        project_planned_workout(plan, catalog_service=service)
    assert service.attempts == 0


def test_non_strength_projection_never_creates_a_native_catalog_service(monkeypatch):
    monkeypatch.setattr(
        planned_module, "CatalogService",
        lambda: pytest.fail("non-strength planning accessed the Garmin exercise catalog"),
    )
    workout = planned_workout_from_dict({
        "schema_version": 1, "key": "run-only", "name": "Run only", "sport": "running",
        "blocks": [{"role": "work", "steps": [{"role": "work", "termination": {"until": "distance", "meters": 1000}}]}],
    })
    assert project_planned_workout(workout).steps[0]["category"] == "CARDIO"


def test_catalog_refresh_rebuilds_the_complete_planned_projection_from_one_snapshot():
    old_catalog = GarminCatalog((
        GarminExercise("PULL_UP", "LAT_PULLDOWN", "Lat Pull-down"),
        GarminExercise("ROW", "EXISTING_NATIVE", "Existing Native Exercise"),
    ))
    new_catalog = GarminCatalog((
        GarminExercise("PULL_UP", "LAT_PULLDOWN_V2", "Lat Pulldown"),
        GarminExercise("ROW", "EXISTING_NATIVE", "Existing Native Exercise"),
        GarminExercise("ROW", "MISSING_NATIVE", "Missing Native Exercise"),
    ))

    class Service:
        attempts = 0

        def get(self):
            return type("Snapshot", (), {"catalog": old_catalog})()

        def refresh_on_miss(self):
            self.attempts += 1
            return type("Snapshot", (), {"catalog": new_catalog})()

    service = Service()
    plan = planned_workout_from_dict(strength_plan([
        {"name": "Lat Pulldown", "sets": [set_with_load(8, 30)],
         "rest_after_exercise": {"until": "time", "seconds": 60}},
        {"name": "Existing Native Exercise", "sets": [set_with_load(8, 30)],
         "rest_after_exercise": {"until": "time", "seconds": 60}},
        {"name": "Missing Native Exercise", "sets": [set_with_load(8, 30)],
         "rest_after_exercise": {"until": "time", "seconds": 60}},
    ]))
    projection = project_planned_workout(plan, catalog_service=service)
    assert [step["exerciseName"] for step in active_steps(projection)] == [
        "LAT_PULLDOWN_V2", "EXISTING_NATIVE", "MISSING_NATIVE"
    ]
    assert service.attempts == 1


def test_native_garmin_resolution_supports_lat_variants_and_qualified_collisions():
    catalog = GarminCatalog((
        GarminExercise("PULL_UP", "LAT_PULLDOWN", "Lat Pull-down"),
        GarminExercise("PULL_UP", "PULL_UP", "Pull-up"),
        GarminExercise("SUSPENSION", "PULL_UP", "Suspension Pull-up"),
        GarminExercise("ROW", "FACE_PULL", "Face Pull"),
        GarminExercise("SUSPENSION", "FACE_PULL", "Suspension Face Pull"),
        GarminExercise("SHRUG", "UPRIGHT_ROW", "Upright Row"),
        GarminExercise("BANDED_EXERCISES", "UPRIGHT_ROW", "Banded Upright Row"),
    ))
    for value in ("Lat Pulldown", "LAT_PULLDOWN", "Lat Pull-down"):
        resolved = planned_module.resolve_garmin_exercise(value, native_catalog=catalog)
        assert resolved.mapping == {"category": "PULL_UP", "name": "LAT_PULLDOWN"}
    with pytest.raises(ExerciseResolutionConflictError):
        planned_module.resolve_garmin_exercise("UPRIGHT_ROW", native_catalog=catalog)
    assert planned_module.resolve_garmin_exercise(
        "UPRIGHT_ROW", garmin_name="SHRUG/UPRIGHT_ROW", native_catalog=catalog
    ).mapping == {"category": "SHRUG", "name": "UPRIGHT_ROW"}


@pytest.mark.parametrize("iterations", [2, 3, 4, 5])
def test_decoder_expands_n_iteration_groups_and_retains_final_rest(iterations):
    decoded = decode_workout_steps(grouped_fixture(iterations))

    assert len(decoded.steps) == iterations * 2
    assert [step["stepType"]["stepTypeKey"] for step in decoded.steps] == [
        value
        for _ in range(iterations)
        for value in ("interval", "rest")
    ]
    assert decoded.repeat_groups[0].iterations == iterations
    assert decoded.repeat_groups[0].skip_last_rest_step is False


def test_decoder_expands_historical_skipped_last_rest_without_rewriting_it():
    decoded = decode_workout_steps(grouped_fixture(3, skip_last_rest=True))

    assert [step["stepType"]["stepTypeKey"] for step in decoded.steps] == [
        "interval",
        "rest",
        "interval",
        "rest",
        "interval",
    ]
    assert decoded.repeat_groups[0].skip_last_rest_step is True


def test_decoder_preserves_manual_rest_termination():
    decoded = decode_workout_steps(grouped_fixture(2, manual_rest=True))

    assert decoded.steps[1]["endCondition"]["conditionTypeKey"] == "lap.button"
    assert decoded.steps[1]["endConditionValue"] is None


@pytest.mark.parametrize("iterations", [0, -1, 1.5, True, "2", None])
def test_decoder_rejects_malformed_repeat_counts(iterations):
    with pytest.raises(WorkoutStepDecodeError, match="numberOfIterations"):
        decode_workout_steps(grouped_fixture(iterations))


def test_decoder_rejects_nested_repeat_groups_before_expansion():
    with pytest.raises(WorkoutStepDecodeError, match="nested"):
        decode_workout_steps(grouped_fixture(2, nested=True))


def test_decoder_rejects_expansion_above_the_safety_bound_before_allocation():
    with pytest.raises(WorkoutStepDecodeError, match="expanded workout step limit"):
        decode_workout_steps(grouped_fixture(10001))


def payload_steps(projection):
    return projection.payload["workoutSegments"][0]["workoutSteps"]


def repeat_groups(projection):
    return [step for step in payload_steps(projection) if step.get("type") == "RepeatGroupDTO"]


def test_approach_sets_emit_native_warmup_steps_with_exercise_reps_and_load():
    plan = planned_workout_from_dict(strength_plan([
        {
            "name": "Bench Press",
            "sets": [
                {**set_with_load(10, 10), "role": "warmup"},
                {**set_with_load(5, 30), "role": "warmup"},
                {**set_with_load(3, 40), "role": "warmup"},
                {**set_with_load(12, 53), "repeat": 3},
            ],
            "rest_between_sets": {"until": "time", "seconds": 120},
            "rest_after_exercise": {"until": "lap"},
        },
    ], warmup={"until": "lap", "description": "General mobility"}))
    projection = project_planned_workout(plan)
    active = active_steps(projection)
    assert [s["stepType"]["stepTypeKey"] for s in active] == ["warmup"] * 4 + ["interval"] * 3
    assert active[0]["exerciseName"] is None  # Existing general warm-up is preserved.
    assert [s["endConditionValue"] for s in active[1:4]] == [10, 5, 3]
    assert [s["weightValue"] for s in active[1:4]] == [10, 30, 40]
    assert all(s["exerciseName"] == "BARBELL_BENCH_PRESS" for s in active[1:])
    assert all(s["weightUnit"]["unitKey"] == "kilogram" for s in active[1:4])
    group = repeat_groups(projection)[0]
    assert group["numberOfIterations"] == 3
    assert group["skipLastRestStep"] is True
    assert payload_steps(projection)[-1]["endCondition"]["conditionTypeKey"] == "lap.button"
    assert "warmup: Bench Press; Warm-up / approximation set" in projection.preview


def test_equal_prescriptions_never_group_across_warmup_and_work_roles():
    plan = planned_workout_from_dict(strength_plan([
        {
            "name": "Dumbbell Lateral Raise",
            "sets": [
                {**set_with_load(8, 3, "per_hand"), "role": "warmup", "repeat": 2},
                {**set_with_load(8, 3, "per_hand"), "role": "work", "repeat": 2},
            ],
            "rest_between_sets": {"until": "time", "seconds": 60},
            "rest_after_exercise": {"until": "time", "seconds": 60},
        },
    ]))
    projection = project_planned_workout(plan)
    groups = repeat_groups(projection)
    assert [g["numberOfIterations"] for g in groups] == [2, 2]
    assert [g["workoutSteps"][0]["stepType"]["stepTypeKey"] for g in groups] == ["warmup", "interval"]
    decoded = decode_workout_steps(projection.payload)
    active = [s for s in decoded.steps if s["stepType"]["stepTypeKey"] != "rest"]
    assert len(active) == 4
    assert all(s["endConditionValue"] == 8 and s["weightValue"] == 3 for s in active)
    assert all("complete both sides" in s["description"] for s in active)


@pytest.mark.parametrize("termination", [{"until": "lap"}, {"until": "time", "seconds": 30}])
def test_non_rep_approach_set_preserves_termination_and_stays_flat(termination):
    plan = planned_workout_from_dict(strength_plan([
        {
            "name": "Bench Press",
            "sets": [{"role": "warmup", "termination": termination,
                      "load": {"kind": "mass", "kg": 30, "basis": "total"}}],
            "rest_after_exercise": {"until": "lap"},
        },
    ]))
    projection = project_planned_workout(plan)
    step = active_steps(projection)[0]
    assert step["stepType"]["stepTypeKey"] == "warmup"
    assert step["endCondition"]["conditionTypeKey"] == (
        "lap.button" if termination["until"] == "lap" else "time"
    )
    assert step["endConditionValue"] == termination.get("seconds")
    assert repeat_groups(projection) == []


def test_equal_strength_sets_emit_one_maximal_repeat_group_with_every_rest():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Dip",
                    "sets": [
                        {"reps": 9, "load": {"kind": "bodyweight"}},
                        {"reps": 9, "load": {"kind": "bodyweight"}},
                        {"reps": 9, "load": {"kind": "bodyweight"}},
                    ],
                    "rest_between_sets": {"until": "time", "seconds": 120},
                    "rest_after_exercise": {"until": "time", "seconds": 120},
                }
            ]
        )
    )

    projection = project_planned_workout(plan)
    groups = repeat_groups(projection)

    assert len(groups) == 1
    assert groups[0]["numberOfIterations"] == 3
    assert groups[0]["skipLastRestStep"] is False
    assert [child["stepType"]["stepTypeKey"] for child in groups[0]["workoutSteps"]] == [
        "interval",
        "rest",
    ]
    assert [step["stepType"]["stepTypeKey"] for step in projection.steps] == [
        "interval",
        "rest",
        "interval",
        "rest",
        "interval",
        "rest",
    ]
    assert "Repeat groups: 3 iterations (skipLastRestStep=false)" in projection.preview
    decoded = decode_workout_steps(projection.payload)
    assert [step["stepType"]["stepTypeKey"] for step in decoded.steps] == [
        step["stepType"]["stepTypeKey"] for step in projection.steps
    ]


@pytest.mark.parametrize(
    "second_run_change",
    [
        {"load": {"kind": "mass", "kg": 54, "basis": "total"}},
        {"description": "paused at the top"},
    ],
)
def test_grouping_is_maximal_and_stops_at_load_or_instruction_changes(second_run_change):
    first = set_with_load(10, 53)
    second = {**set_with_load(10, 53), **second_run_change}
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Bench Press",
                    "sets": [first, first, second, second],
                    "rest_between_sets": {"until": "time", "seconds": 75},
                    "rest_after_exercise": {"until": "time", "seconds": 75},
                }
            ]
        )
    )

    groups = repeat_groups(project_planned_workout(plan))

    assert [group["numberOfIterations"] for group in groups] == [2, 2]


@pytest.mark.parametrize(
    ("load", "expected_weight", "expected_description"),
    [
        ({"kind": "bodyweight"}, None, "bodyweight"),
        ({"kind": "mass", "kg": 5, "basis": "per_hand"}, 5, "both sides"),
    ],
)
def test_group_preserves_bodyweight_and_per_hand_load_semantics(
    load, expected_weight, expected_description
):
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Dumbbell Lateral Raise",
                    "sets": [
                        {"reps": 15, "load": load},
                        {"reps": 15, "load": load},
                    ],
                    "rest_between_sets": {"until": "time", "seconds": 75},
                    "rest_after_exercise": {"until": "time", "seconds": 75},
                }
            ]
        )
    )

    group = repeat_groups(project_planned_workout(plan))[0]
    child = group["workoutSteps"][0]

    assert child["weightValue"] == expected_weight
    assert expected_description in child["description"]
    if expected_weight is not None:
        assert "per hand" in child["description"]
        assert "weightBasis" not in child
        assert child["weightUnit"]["unitKey"] == "kilogram"


def test_manual_bilbo_stays_flat_while_following_normal_sets_group():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Barbell Bench Press",
                    "sets": [
                        {
                            "termination": {"until": "lap"},
                            "load": {"kind": "mass", "kg": 53, "basis": "total"},
                            "description": "Bilbo set",
                        },
                        {"reps": 12, "load": {"kind": "mass", "kg": 53, "basis": "total"}},
                        {"reps": 12, "load": {"kind": "mass", "kg": 53, "basis": "total"}},
                    ],
                    "rest_between_sets": {"until": "time", "seconds": 75},
                    "rest_after_exercise": {"until": "time", "seconds": 75},
                }
            ]
        )
    )

    projection = project_planned_workout(plan)
    groups = repeat_groups(projection)

    assert len(groups) == 1
    assert groups[0]["numberOfIterations"] == 2
    assert payload_steps(projection)[0]["stepType"]["stepTypeKey"] == "interval"
    assert payload_steps(projection)[0]["endCondition"]["conditionTypeKey"] == "lap.button"


def test_explicit_separate_side_rounds_remain_flat_in_garmin_payload():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Dumbbell Bulgarian Split Squat",
                    "sets": [
                        set_with_load(11, 12, "per_hand"),
                        set_with_load(11, 12, "per_hand"),
                    ],
                    "sides": ["left", "right"],
                    "rest_between_sides": {"until": "time", "seconds": 60},
                    "rest_between_sets": {"until": "time", "seconds": 90},
                    "rest_after_exercise": {"until": "time", "seconds": 90},
                }
            ]
        )
    )

    projection = project_planned_workout(plan)

    assert repeat_groups(projection) == []
    assert all(step.get("type") != "RepeatGroupDTO" for step in payload_steps(projection))


def test_missing_final_strength_rest_is_rejected_before_projection():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Face Pull",
                    "sets": [set_with_load(12, 5)],
                    "rest_between_sets": None,
                    "rest_after_exercise": None,
                }
            ]
        )
    )

    with pytest.raises(ValueError, match="rest_after_exercise"):
        project_planned_workout(plan)


def test_missing_inter_set_strength_rest_is_rejected_before_projection():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Face Pull",
                    "sets": [set_with_load(12, 5), set_with_load(12, 5)],
                    "rest_between_sets": None,
                    "rest_after_exercise": {"until": "time", "seconds": 75},
                }
            ]
        )
    )

    with pytest.raises(ValueError, match="rest_between_sets"):
        project_planned_workout(plan)


@pytest.mark.parametrize("iterations", [2, 3, 4])
@pytest.mark.parametrize("terminal_rest", [
    {"until": "time", "seconds": 120},
    {"until": "lap"},
])
def test_different_final_rest_groups_all_sets_and_replaces_only_last_rest(
    iterations, terminal_rest
):
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Face Pull",
                    "sets": [set_with_load(12, 5)] * iterations,
                    "rest_between_sets": {"until": "time", "seconds": 75},
                    "rest_after_exercise": terminal_rest,
                }
            ]
        )
    )

    projection = project_planned_workout(plan)

    group, final_rest = payload_steps(projection)
    assert group["numberOfIterations"] == iterations
    assert group["skipLastRestStep"] is True
    assert final_rest["endCondition"]["conditionTypeKey"] == (
        "time" if terminal_rest["until"] == "time" else "lap.button"
    )
    decoded = decode_workout_steps(projection.payload)
    assert [
        step["endConditionValue"]
        for step in decoded.steps
        if step["stepType"]["stepTypeKey"] == "rest"
    ] == [75] * (iterations - 1) + [terminal_rest.get("seconds")]
    # Read-back expansion must reproduce preview, including the manual terminal
    # editing phase, without an extra inter-set rest after the last series.
    assert [
        (step["stepType"]["stepTypeKey"], step["endConditionValue"], step["description"])
        for step in decoded.steps
    ] == [
        (step["stepType"]["stepTypeKey"], step["endConditionValue"], step["description"])
        for step in projection.steps
    ]
    assert "skipLastRestStep=true" in projection.preview


def test_bench_to_unilateral_transition_has_one_rest_and_one_series_for_both_arms():
    plan = planned_workout_from_dict(strength_plan([
        {
            "name": "Bench Press",
            "sets": [set_with_load(12, 53)] * 3,
            "rest_between_sets": {"until": "time", "seconds": 180},
            "rest_after_exercise": {"until": "time", "seconds": 240},
        },
        {
            "name": "Dumbbell Lateral Raise",
            "sets": [set_with_load(16, 5, "per_hand")] * 2,
            "rest_between_sets": {"until": "time", "seconds": 90},
            "rest_after_exercise": {"until": "time", "seconds": 90},
        },
    ]))
    projection = project_planned_workout(plan)
    bench, transition, unilateral = payload_steps(projection)
    assert bench["numberOfIterations"] == 3
    assert bench["skipLastRestStep"] is True
    assert transition["endConditionValue"] == 240
    assert unilateral["numberOfIterations"] == 2
    assert unilateral["skipLastRestStep"] is False
    child = unilateral["workoutSteps"][0]
    assert child["endConditionValue"] == 16
    assert child["weightValue"] == 5
    assert "both sides" in child["description"]
    assert "per hand" in child["description"]
    steps = decode_workout_steps(projection.payload).steps
    assert [s["endConditionValue"] for s in steps if s["stepType"]["stepTypeKey"] == "rest"] == [180, 180, 240, 90, 90]


def test_changed_load_before_different_transition_preserves_group_boundaries():
    plan = planned_workout_from_dict(strength_plan([
        {
            "name": "Bench Press",
            "sets": [set_with_load(12, 53)] * 2 + [set_with_load(10, 54)] * 2,
            "rest_between_sets": {"until": "time", "seconds": 180},
            "rest_after_exercise": {"until": "time", "seconds": 240},
        },
    ]))
    projection = project_planned_workout(plan)
    first, last, rest = payload_steps(projection)
    assert first["numberOfIterations"] == last["numberOfIterations"] == 2
    assert first["skipLastRestStep"] is False
    assert last["skipLastRestStep"] is True
    assert first["workoutSteps"][0]["weightValue"] == 53
    assert last["workoutSteps"][0]["weightValue"] == 54
    assert rest["endConditionValue"] == 240


def test_rdl_transition_rest_is_preserved_after_final_set_before_next_exercise():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Romanian Deadlift",
                    "sets": [set_with_load(10, 83), set_with_load(10, 83), set_with_load(10, 83)],
                    "rest_between_sets": {"until": "time", "seconds": 165},
                    "rest_after_exercise": {"until": "time", "seconds": 165},
                },
                {
                    "name": "Barbell Hip Thrust with Bench",
                    "sets": [set_with_load(11, 80), set_with_load(11, 80)],
                    "rest_between_sets": {"until": "time", "seconds": 165},
                    "rest_after_exercise": {"until": "time", "seconds": 165},
                },
            ]
        )
    )

    projection = project_planned_workout(plan)
    steps = projection.steps

    assert [step["stepOrder"] for step in steps] == list(range(1, 11))
    assert [step["stepType"]["stepTypeKey"] for step in steps] == [
        "interval",
        "rest",
        "interval",
        "rest",
        "interval",
        "rest",
        "interval",
        "rest",
        "interval",
        "rest",
    ]
    assert steps[5]["endConditionValue"] == 165
    assert steps[6]["exerciseName"] == "BARBELL_HIP_THRUST_WITH_BENCH"
    assert steps[5]["description"] == "Rest 165 seconds before Barbell Hip Thrust with Bench"


def test_unilateral_sets_are_combined_by_default_and_rest_after_both_sides():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Dumbbell Lateral Raise",
                    "sets": [set_with_load(15, 12.5, "per_hand"), set_with_load(15, 12.5, "per_hand")],
                    "rest_between_sets": {"until": "time", "seconds": 75},
                    "rest_after_exercise": {"until": "time", "seconds": 75},
                }
            ]
        )
    )

    projection = project_planned_workout(plan)
    active = active_steps(projection)
    rests = [step for step in projection.steps if step["stepType"]["stepTypeKey"] == "rest"]

    assert len(active) == 2
    assert [step["endConditionValue"] for step in active] == [15, 15]
    assert all(step["endCondition"]["conditionTypeKey"] == "reps" for step in active)
    assert all("both sides" in step["description"] for step in active)
    assert [step["weightValue"] for step in active] == [12.5, 12.5]
    assert all(step["weightUnit"]["unitKey"] == "kilogram" for step in active)
    assert all("12.5 kg per hand" in step["description"] for step in active)
    assert [step["endConditionValue"] for step in rests] == [75, 75]


def test_explicit_separate_side_rounds_include_side_and_side_rest():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Dumbbell Bulgarian Split Squat",
                    "sets": [set_with_load(11, 12, "per_hand"), set_with_load(11, 12, "per_hand")],
                    "sides": ["left", "right"],
                    "rest_between_sides": {"until": "time", "seconds": 60},
                    "rest_between_sets": {"until": "time", "seconds": 90},
                    "rest_after_exercise": {"until": "time", "seconds": 90},
                }
            ]
        )
    )

    projection = project_planned_workout(plan)

    assert [
        "left side" in step["description"]
        for step in active_steps(projection)
    ] == [True, False, True, False]
    assert [
        "right side" in step["description"]
        for step in active_steps(projection)
    ] == [False, True, False, True]
    assert all("side" not in step for step in active_steps(projection))
    assert [step["endConditionValue"] for step in projection.steps if step["stepType"]["stepTypeKey"] == "rest"] == [
        60,
        90,
        60,
        90,
    ]


def test_missing_final_rest_is_rejected_even_when_warmup_exists():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Squat",
                    "sets": [set_with_load(5, 100)],
                    "rest_between_sets": None,
                    "rest_after_exercise": None,
                }
            ],
            warmup={"until": "lap", "description": "8-10 min"},
        )
    )

    with pytest.raises(ValueError, match="rest_after_exercise"):
        project_planned_workout(plan)


def test_timed_and_manual_lap_sets_preserve_termination_and_load():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Barbell Bench Press",
                    "sets": [
                        {
                            "termination": {"until": "time", "seconds": 48.5},
                            "load": {"kind": "mass", "kg": 50, "basis": "total"},
                            "description": "Bilbo set",
                        },
                        {
                            "termination": {"until": "lap"},
                            "load": {"kind": "mass", "kg": 45, "basis": "total"},
                            "description": "Bilbo set",
                        },
                    ],
                    "rest_between_sets": {"until": "time", "seconds": 75},
                    "rest_after_exercise": {"until": "lap"},
                }
            ]
        )
    )

    active = active_steps(project_planned_workout(plan))

    assert active[0]["endCondition"]["conditionTypeKey"] == "time"
    assert active[0]["endConditionValue"] == 48.5
    assert active[0]["weightValue"] == 50
    assert active[0]["weightUnit"]["unitKey"] == "kilogram"
    assert active[0]["preferredEndConditionUnit"] is None
    assert active[1]["endCondition"]["conditionTypeKey"] == "lap.button"
    assert active[1]["endConditionValue"] is None
    assert active[1]["weightValue"] == 45
    assert active[1]["weightUnit"]["unitKey"] == "kilogram"


def test_explicit_substitute_exposes_original_and_catalog_identity():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Dragon Flag",
                    "garmin_name": "Reverse Crunch on a Bench",
                    "sets": [{"reps": 8, "load": {"kind": "bodyweight"}}],
                    "rest_between_sets": {"until": "time", "seconds": 75},
                    "rest_after_exercise": {"until": "time", "seconds": 75},
                }
            ]
        )
    )

    projection = project_planned_workout(plan)
    step = active_steps(projection)[0]

    assert step["exerciseName"] == "REVERSE_CRUNCH_ON_A_BENCH"
    assert step["category"] == "CRUNCH"
    assert "originalExerciseName" not in step
    assert "Dragon Flag" in step["description"]
    assert "Reverse Crunch on a Bench" in step["description"]


def test_katana_uses_authorized_garmin_approximation_and_preserves_unilateral_cues():
    plan = planned_workout_from_dict(strength_plan([
        {
            "name": "Katana",
            "sets": [set_with_load(12, 7.5, "per_hand")] * 2,
            "rest_between_sets": {"until": "time", "seconds": 90},
            "rest_after_exercise": {"until": "time", "seconds": 90},
        },
    ]))

    projection = project_planned_workout(plan)
    active = active_steps(projection)

    assert projection.resolutions[0].source == "authorized_approximation"
    assert projection.resolutions[0].instructions == (
        "Perform one arm at a time on each set.",
        "Repetitions and load are per arm; complete both arms before resting.",
    )
    assert [(step["category"], step["exerciseName"]) for step in active] == [
        ("TRICEPS_EXTENSION", "CABLE_OVERHEAD_TRICEPS_EXTENSION")
    ] * 2
    assert all("one arm at a time" in step["description"] for step in active)
    assert all("per arm" in step["description"] and "both arms before resting" in step["description"] for step in active)
    assert all("7.5 kg per hand" in step["description"] and "complete both sides" in step["description"] for step in active)
    group = repeat_groups(projection)[0]
    assert group["numberOfIterations"] == 2
    assert group["skipLastRestStep"] is False
    assert [step["endConditionValue"] for step in decode_workout_steps(projection.payload).steps if step["stepType"]["stepTypeKey"] == "rest"] == [90, 90]


@pytest.mark.parametrize(
    "source_name",
    [
        "Katana unilateral",
        "Single-arm cable overhead triceps extension",
        "Single Arm Overhead Cable Tricep Extension",
        "Extensión de Tríceps a Una Mano por Encima de la Cabeza en Polea",
    ],
)
def test_authorized_mapping_resolves_identity_and_source_provider_names(source_name):
    plan = planned_workout_from_dict(strength_plan([
        {
            "name": source_name,
            "sets": [set_with_load(12, 7.5, "per_hand")],
            "rest_between_sets": None,
            "rest_after_exercise": {"until": "time", "seconds": 90},
        },
    ]))

    projection = project_planned_workout(plan)
    step = active_steps(projection)[0]

    assert step["category"] == "TRICEPS_EXTENSION"
    assert step["exerciseName"] == "CABLE_OVERHEAD_TRICEPS_EXTENSION"
    assert "one arm at a time" in step["description"]
    assert "per arm" in step["description"]


def test_explicit_same_garmin_choice_keeps_authorized_unilateral_instructions():
    plan = planned_workout_from_dict(strength_plan([
        {
            "name": "Katana",
            "garmin_name": "Cable Overhead Triceps Extension",
            "sets": [set_with_load(12, 7.5, "per_hand")],
            "rest_between_sets": None,
            "rest_after_exercise": {"until": "time", "seconds": 90},
        },
    ]))

    step = active_steps(project_planned_workout(plan))[0]

    assert step["exerciseName"] == "CABLE_OVERHEAD_TRICEPS_EXTENSION"
    assert "one arm at a time" in step["description"]
    assert "both arms before resting" in step["description"]


def test_cross_policy_collision_is_visible_but_explicit_destination_disambiguates(monkeypatch):
    catalog = ExerciseCatalog((
        ExerciseIdentity(
            key="verified_exact", name="Exact global identity",
            providers={
                "fitbod": ProviderBinding("Colliding source", verification="user-confirmed"),
                "garmin": ProviderBinding(
                    "Exact Garmin", category="ROW", enum="EXACT_ENUM",
                    verification="verified",
                ),
            },
        ),
        ExerciseIdentity(
            key="authorized_approx", name="Approximate global identity",
            providers={
                "fitbod": ProviderBinding("Colliding source", verification="user-confirmed"),
                "garmin": ProviderBinding(
                    "Approximate Garmin", equivalence="approximate",
                    category="ROW", enum="APPROX_ENUM",
                    mapping_policy="authorized_approximation",
                    instructions=("Approved execution cue.",),
                ),
            },
        ),
    ))
    monkeypatch.setattr(planned_module, "load_packaged_exercise_catalog", lambda: catalog)
    garmin_dict = {
        "EXACT GARMIN": {"category": "ROW", "name": "EXACT_ENUM"},
        "APPROXIMATE GARMIN": {"category": "ROW", "name": "APPROX_ENUM"},
    }

    with pytest.raises(ExerciseResolutionConflictError, match="conflicting Garmin mappings"):
        planned_module.resolve_garmin_exercise("Colliding source", garmin_dict=garmin_dict)

    explicit = planned_module.resolve_garmin_exercise(
        "Colliding source", garmin_name="Approximate Garmin", garmin_dict=garmin_dict
    )
    assert explicit.mapping == {"category": "ROW", "name": "APPROX_ENUM"}
    assert explicit.instructions == ("Approved execution cue.",)


def test_global_identity_wins_over_its_same_unverified_provider_alias_and_keeps_instructions(monkeypatch):
    catalog = ExerciseCatalog((
        ExerciseIdentity(
            "same_global_and_source", "Restricted label",
            providers={
                "fitbod": ProviderBinding(
                    "Restricted label", equivalence="exact", verification="not verified"
                ),
                "garmin": ProviderBinding(
                    "Approved approximate target", equivalence="approximate",
                    category="ROW", enum="APPROXIMATE_ENUM",
                    mapping_policy="authorized_approximation",
                    instructions=("Preserve the approved execution cue.",),
                ),
            },
        ),
    ))
    monkeypatch.setattr(planned_module, "load_packaged_exercise_catalog", lambda: catalog)

    resolution = planned_module.resolve_garmin_exercise(
        "Restricted-label",
        garmin_dict={"APPROVED APPROXIMATE TARGET": {
            "category": "ROW", "name": "APPROXIMATE_ENUM"
        }},
    )

    assert resolution.source == "authorized_approximation"
    assert resolution.instructions == ("Preserve the approved execution cue.",)


def test_explicit_exact_and_approximate_shared_target_collision_is_visible(monkeypatch):
    shared_source = ProviderBinding("Shared source", verification="user-confirmed")
    catalog = ExerciseCatalog((
        ExerciseIdentity(
            "exact_identity", "Exact identity", providers={
                "fitbod": shared_source,
                "garmin": ProviderBinding(
                    "Shared Garmin target", category="ROW", enum="SHARED_ENUM",
                    verification="verified",
                ),
            },
        ),
        ExerciseIdentity(
            "approx_identity", "Approximate identity", providers={
                "fitbod": shared_source,
                "garmin": ProviderBinding(
                    "Shared Garmin target", equivalence="approximate", category="ROW",
                    enum="SHARED_ENUM", mapping_policy="authorized_approximation",
                    instructions=("Approximate-only execution cue.",),
                ),
            },
        ),
    ))
    monkeypatch.setattr(planned_module, "load_packaged_exercise_catalog", lambda: catalog)
    garmin_dict = {"SHARED GARMIN TARGET": {"category": "ROW", "name": "SHARED_ENUM"}}

    with pytest.raises(ExerciseResolutionConflictError, match="conflicting Garmin mappings"):
        planned_module.resolve_garmin_exercise(
            "Shared source", garmin_name="Shared Garmin target", garmin_dict=garmin_dict
        )


def test_explicit_shared_target_with_multiple_source_identities_is_conflict(monkeypatch):
    target = ProviderBinding(
        "Shared Garmin destination", equivalence="approximate", category="ROW",
        enum="SHARED_ENUM", mapping_policy="authorized_approximation",
    )
    catalog = ExerciseCatalog((
        ExerciseIdentity(
            "first", "First global identity",
            providers={
                "fitbod": ProviderBinding("Shared source", verification="user-confirmed"),
                "garmin": ProviderBinding(
                    "Shared Garmin destination", equivalence="approximate", category="ROW",
                    enum="SHARED_ENUM", mapping_policy="authorized_approximation",
                    instructions=("First execution condition.",),
                ),
            },
        ),
        ExerciseIdentity(
            "second", "Second global identity",
            providers={
                "fitbod": ProviderBinding("Shared source", verification="user-confirmed"),
                "garmin": ProviderBinding(
                    target.name, equivalence=target.equivalence, category=target.category,
                    enum=target.enum, mapping_policy=target.mapping_policy,
                    instructions=("Different execution condition.",),
                ),
            },
        ),
    ))
    monkeypatch.setattr(planned_module, "load_packaged_exercise_catalog", lambda: catalog)
    garmin_dict = {"SHARED GARMIN DESTINATION": {"category": "ROW", "name": "SHARED_ENUM"}}

    with pytest.raises(ExerciseResolutionConflictError, match="conflicting Garmin mappings for explicit destination"):
        planned_module.resolve_garmin_exercise(
            "Shared source", garmin_name="Shared Garmin destination", garmin_dict=garmin_dict
        )


@pytest.mark.parametrize("verification", [None, "unverified", "not independently re-verified"])
def test_planned_route_rejects_nonpositive_source_alias_but_keeps_global_identity(
    monkeypatch, verification
):
    catalog = ExerciseCatalog((
        ExerciseIdentity(
            "verified_global", "Global canonical identity",
            providers={
                "fitbod": ProviderBinding(
                    "Restricted provider alias", verification=verification
                ),
                "garmin": ProviderBinding(
                    "Verified Garmin", category="ROW", enum="VERIFIED_ENUM",
                    verification="verified",
                ),
            },
        ),
    ))
    monkeypatch.setattr(planned_module, "load_packaged_exercise_catalog", lambda: catalog)
    garmin_dict = {"VERIFIED GARMIN": {"category": "ROW", "name": "VERIFIED_ENUM"}}

    with pytest.raises(ExerciseResolutionError):
        planned_module.resolve_garmin_exercise("Restricted provider alias", garmin_dict=garmin_dict)
    resolution = planned_module.resolve_garmin_exercise(
        "Global canonical identity", garmin_dict=garmin_dict
    )
    assert resolution.mapping == {"category": "ROW", "name": "VERIFIED_ENUM"}


def test_generic_catalog_authorized_mapping_needs_no_exercise_key_special_case(monkeypatch):
    catalog = ExerciseCatalog((
        ExerciseIdentity(
            key="future_directional_alias",
            name="Future Directional Exercise",
            aliases=("Future alias",),
            providers={
                "fitbod": ProviderBinding(
                    "Fitbod Future Name", aliases=("Fitbod Alias",), verification="user-confirmed"
                ),
                "garmin": ProviderBinding(
                    "Future Garmin Substitute",
                    equivalence="approximate",
                    category="ROW",
                    enum="FUTURE_GARMIN_ENUM",
                    mapping_policy="authorized_approximation",
                    instructions=("Use the approved special cue.",),
                ),
            },
        ),
    ))
    monkeypatch.setattr(planned_module, "load_packaged_exercise_catalog", lambda: catalog)
    garmin_dict = {"FUTURE GARMIN SUBSTITUTE": {"category": "ROW", "name": "FUTURE_GARMIN_ENUM"}}
    for source_name in ("Future Directional Exercise", "Fitbod Future Name", "Fitbod Alias"):
        resolution = planned_module.resolve_garmin_exercise(source_name, garmin_dict=garmin_dict)
        assert resolution.source == "authorized_approximation"
        assert resolution.instructions == ("Use the approved special cue.",)


def test_approximate_mapping_without_authorization_is_not_auto_resolved(monkeypatch):
    catalog = ExerciseCatalog((
        ExerciseIdentity(
            key="unapproved_approximation",
            name="Unapproved Source",
            providers={
                "fitbod": ProviderBinding("Fitbod Unapproved"),
                "garmin": ProviderBinding(
                    "Unapproved Garmin Substitute",
                    equivalence="approximate",
                    category="ROW",
                    enum="UNAPPROVED_ENUM",
                    instructions=("Do not attach this without authorization.",),
                ),
            },
        ),
    ))
    monkeypatch.setattr(planned_module, "load_packaged_exercise_catalog", lambda: catalog)

    with pytest.raises(ExerciseResolutionError, match="no unambiguous Garmin mapping"):
        planned_module.resolve_garmin_exercise(
            "Fitbod Unapproved",
            garmin_dict={"UNAPPROVED GARMIN SUBSTITUTE": {"category": "ROW", "name": "UNAPPROVED_ENUM"}},
        )


@pytest.mark.parametrize("name", ["Tuck Dragon Flag", "Dumbbell Rear Delt Raise"])
def test_approximate_skill_only_substitutions_are_not_automatically_routed(name):
    with pytest.raises(ExerciseResolutionError):
        planned_module.resolve_garmin_exercise(name)


@pytest.mark.parametrize("name", ["Standing Barbell Calf Raise", "Barbell Incline Bench Press"])
def test_unverified_exact_workflow_suggestions_do_not_create_automatic_routes(name):
    with pytest.raises(ExerciseResolutionError, match="no unambiguous Garmin mapping"):
        planned_module.resolve_garmin_exercise(name, garmin_dict={})


def test_automatic_source_ambiguity_survives_missing_garmin_destination(monkeypatch):
    catalog = ExerciseCatalog((
        ExerciseIdentity("first", "First exercise", providers={
            "fitbod": ProviderBinding("Shared source", verification="verified"),
            "garmin": ProviderBinding(
                "Target", category="ROW", enum="TARGET", verification="verified",
            ),
        }),
        ExerciseIdentity("second", "Second exercise", providers={
            "fitbod": ProviderBinding("Shared source", verification="verified"),
        }),
    ))
    monkeypatch.setattr(planned_module, "load_packaged_exercise_catalog", lambda: catalog)
    native_catalog = {"TARGET": {"category": "ROW", "name": "TARGET"}}

    with pytest.raises(ExerciseResolutionConflictError, match="first, second"):
        planned_module.resolve_garmin_exercise("Shared source", garmin_dict=native_catalog)

    explicit = planned_module.resolve_garmin_exercise(
        "Shared source", garmin_name="Target", garmin_dict=native_catalog,
    )
    assert explicit.source == "explicit_garmin_name"
    assert explicit.mapping == {"category": "ROW", "name": "TARGET"}


@pytest.mark.parametrize(("source_name", "native_name", "category", "enum"), [
    ("Reverse Nordic Curl", "Air Squat", "SQUAT", "AIR_SQUAT"),
    ("Curl femoral acostado unilateral en polea", "Weighted Leg Curl", "LEG_CURL", "WEIGHTED_LEG_CURL"),
])
def test_profile_substitution_does_not_auto_route_planned_workout(source_name, native_name, category, enum):
    native_catalog = {native_name.upper(): {"category": category, "name": enum}}
    with pytest.raises(ExerciseResolutionError, match="no unambiguous Garmin mapping"):
        planned_module.resolve_garmin_exercise(source_name, garmin_dict=native_catalog)
    explicit = planned_module.resolve_garmin_exercise(
        source_name, garmin_name=native_name, garmin_dict=native_catalog,
    )
    assert explicit.mapping == {"category": category, "name": enum}
    assert explicit.source == "explicit_garmin_name"


def test_generic_garmin_katana_label_does_not_reverse_infer_unilateral_identity():
    plan = planned_workout_from_dict(strength_plan([
        {
            "name": "Cable Overhead Triceps Extension",
            "sets": [set_with_load(12, 7.5, "per_hand")],
            "rest_between_sets": None,
            "rest_after_exercise": {"until": "time", "seconds": 90},
        },
    ]))

    projection = project_planned_workout(plan)
    step = active_steps(projection)[0]

    assert projection.resolutions[0].source == "catalog"
    assert step["exerciseName"] == "CABLE_OVERHEAD_TRICEPS_EXTENSION"
    assert "one arm at a time" not in step["description"]
    assert "both arms before resting" not in step["description"]


def test_unresolved_exercise_is_rejected_instead_of_projecting_unknown():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Exercise That Garmin Does Not Have",
                    "sets": [{"reps": 8, "load": {"kind": "bodyweight"}}],
                    "rest_between_sets": None,
                    "rest_after_exercise": {"until": "time", "seconds": 75},
                }
            ]
        )
    )

    with pytest.raises(ExerciseResolutionError, match="Exercise That Garmin"):
        project_planned_workout(plan)


def test_repeated_endurance_blocks_are_flattened_and_keep_power_target_bounds():
    plan = planned_workout_from_dict(
        {
            "schema_version": 1,
            "key": "bike-intervals",
            "name": "Indoor Bike Intervals",
            "sport": "cycling",
            "context": "indoor",
            "blocks": [
                {"role": "warmup", "steps": [{"termination": {"until": "time", "seconds": 600}}]},
                {
                    "role": "work",
                    "repeat": 2,
                    "steps": [
                        {
                            "termination": {"until": "time", "seconds": 180},
                            "target": {"kind": "power", "watts": {"min": 200, "max": 220}},
                        },
                        {"role": "recovery", "termination": {"until": "time", "seconds": 120}},
                    ],
                },
                {"role": "cooldown", "steps": [{"termination": {"until": "time", "seconds": 300}}]},
            ],
        }
    )

    projection = project_planned_workout(plan)
    assert [step["stepOrder"] for step in projection.steps] == list(range(1, 7))
    assert [step["stepType"]["stepTypeKey"] for step in projection.steps] == [
        "warmup",
        "interval",
        "recovery",
        "interval",
        "recovery",
        "cooldown",
    ]
    assert [(step["targetValueOne"], step["targetValueTwo"], step["targetValueUnit"]) for step in projection.steps if step.get("targetValueUnit")] == [
        (200, 220, "watts"),
        (200, 220, "watts"),
    ]


def test_preview_renders_the_same_projected_step_sequence_and_load_basis():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Dumbbell Lateral Raise",
                    "sets": [set_with_load(15, 12.5, "per_hand")],
                    "rest_between_sets": None,
                    "rest_after_exercise": {"until": "time", "seconds": 75},
                }
            ]
        )
    )
    projection = project_planned_workout(plan)
    preview = render_planned_workout(plan)

    assert preview == projection.preview
    assert "Dumbbell Lateral Raise" in preview
    assert "12.5 kg per hand" in preview
    assert "both sides" in preview


@pytest.mark.parametrize(
    ("name", "category", "enum"),
    [
        ("FACE_PULL", "ROW", "FACE_PULL"),
        ("PULL_UP", "PULL_UP", "PULL_UP"),
    ],
)
def test_legacy_garmin_enum_spelling_keeps_custom_override_precedence(name, category, enum):
    resolution = planned_module.resolve_garmin_exercise(name)

    assert resolution.source == "existing_mapping"
    assert resolution.mapping == {"category": category, "name": enum}


def test_verified_exact_cross_provider_binding_routes_without_policy(monkeypatch):
    catalog = ExerciseCatalog((
        ExerciseIdentity(
            key="verified_exact_cross_provider",
            name="Verified Source Exercise",
            aliases=("Verified Source Alias",),
            providers={
                "fitbod": ProviderBinding(
                    "Fitbod Verified Name", aliases=("Fitbod Verified Alias",),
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
    monkeypatch.setattr(planned_module, "load_packaged_exercise_catalog", lambda: catalog)

    for source_name in (
        "Verified Source Exercise",
        "Verified Source Alias",
        "Fitbod Verified Name",
        "Fitbod Verified Alias",
    ):
        resolution = planned_module.resolve_garmin_exercise(
            source_name,
            garmin_dict={"VERIFIED GARMIN EXERCISE": {"category": "ROW", "name": "VERIFIED_GARMIN_ENUM"}},
        )
        assert resolution.mapping == {"category": "ROW", "name": "VERIFIED_GARMIN_ENUM"}
        assert resolution.instructions == ()


def test_existing_mapping_precedes_conflicting_catalog_entry():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Face Pull",
                    "sets": [{"reps": 12, "load": {"kind": "bodyweight"}}],
                    "rest_between_sets": None,
                    "rest_after_exercise": {"until": "time", "seconds": 75},
                }
            ]
        )
    )

    projection = project_planned_workout(
        plan,
        garmin_dict={
            "FACE PULL": {"category": "SUSPENSION", "name": "FACE_PULL"}
        },
    )

    assert projection.steps[0]["category"] == "ROW"
    assert projection.steps[0]["exerciseName"] == "FACE_PULL"


def test_explicit_garmin_name_precedes_existing_generic_mapping():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Face Pull",
                    "garmin_name": "Face Pull",
                    "sets": [{"reps": 12, "load": {"kind": "bodyweight"}}],
                    "rest_between_sets": None,
                    "rest_after_exercise": {"until": "time", "seconds": 75},
                }
            ]
        )
    )

    projection = project_planned_workout(
        plan,
        garmin_dict={
            "FACE PULL": {"category": "SUSPENSION", "name": "FACE_PULL"}
        },
    )

    assert projection.steps[0]["category"] == "SUSPENSION"
    assert projection.steps[0]["exerciseName"] == "FACE_PULL"


def test_ambiguous_normalized_catalog_mapping_is_rejected():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Mystery Move",
                    "sets": [{"reps": 8, "load": {"kind": "bodyweight"}}],
                    "rest_between_sets": None,
                    "rest_after_exercise": {"until": "time", "seconds": 75},
                }
            ]
        )
    )

    with pytest.raises(ExerciseResolutionConflictError, match="conflicting"):
        project_planned_workout(
            plan,
            garmin_dict={
                "MYSTERY_MOVE": {"category": "A", "name": "MOVE_A"},
                "Mystery Move": {"category": "B", "name": "MOVE_B"},
            },
        )


def test_provider_step_limit_fails_without_truncating_sequence():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Squat",
                    "sets": [{"reps": 5, "load": {"kind": "bodyweight"}}],
                    "rest_between_sets": None,
                    "rest_after_exercise": {"until": "time", "seconds": 75},
                }
            ]
        )
    )

    with pytest.raises(ProviderStepLimitError, match="truncated"):
        project_planned_workout(plan, max_steps=0)


def test_running_power_preserves_range_and_time_termination():
    plan = planned_workout_from_dict(
        {
            "schema_version": 1,
            "key": "running-power",
            "name": "Running Power",
            "sport": "running",
            "blocks": [
                {
                    "role": "work",
                    "repeat": 5,
                    "steps": [
                        {
                            "termination": {"until": "time", "seconds": 180},
                            "target": {"kind": "power", "watts": {"min": 250, "max": 270}},
                        },
                        {"role": "recovery", "termination": {"until": "time", "seconds": 120}},
                    ],
                }
            ],
        }
    )

    projection = project_planned_workout(plan)

    assert len(projection.steps) == 10
    assert all(step["endCondition"]["conditionTypeKey"] == "time" for step in projection.steps)
    assert [(step["targetValueOne"], step["targetValueTwo"], step["targetValueUnit"]) for step in projection.steps[::2]] == [(250, 270, "watts")] * 5


def test_running_distance_keeps_pace_bounds_in_explicit_seconds_per_km():
    plan = planned_workout_from_dict(
        {
            "schema_version": 1,
            "key": "running-distance",
            "name": "400m Repeats",
            "sport": "running",
            "blocks": [
                {
                    "role": "work",
                    "repeat": 2,
                    "steps": [
                        {
                            "termination": {"until": "distance", "meters": 400},
                            "target": {"kind": "pace", "seconds_per_km": {"min": 240, "max": 270}},
                        },
                        {"role": "recovery", "termination": {"until": "time", "seconds": 90}},
                    ],
                }
            ],
        }
    )

    work = project_planned_workout(plan).steps[0]
    assert work["endCondition"]["conditionTypeKey"] == "distance"
    assert work["endConditionValue"] == 400
    assert (work["targetValueOne"], work["targetValueTwo"], work["targetValueUnit"]) == (240, 270, "seconds_per_km")


def test_cycling_cadence_target_is_preserved_and_running_cadence_is_rejected():
    cycling = planned_workout_from_dict(
        {
            "schema_version": 1,
            "key": "cycling-cadence",
            "name": "Cadence",
            "sport": "cycling",
            "blocks": [
                {
                    "role": "work",
                    "steps": [
                        {
                            "termination": {"until": "time", "seconds": 60},
                            "target": {"kind": "cadence", "rpm": {"min": 85, "max": 95}},
                        }
                    ],
                }
            ],
        }
    )
    step = project_planned_workout(cycling).steps[0]
    assert (step["targetValueOne"], step["targetValueTwo"], step["targetValueUnit"]) == (85, 95, "rpm")

    with pytest.raises(ValueError, match="cadence"):
        planned_workout_from_dict(
            {
                "schema_version": 1,
                "key": "running-cadence",
                "name": "Unsupported Cadence",
                "sport": "running",
                "blocks": [
                    {
                        "role": "work",
                        "steps": [
                            {
                                "termination": {"until": "time", "seconds": 60},
                                "target": {"kind": "cadence", "rpm": 90},
                            }
                        ],
                    }
                ],
            }
        )


def test_strength_payload_matches_accepted_provider_fixture():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Squat",
                    "sets": [{"reps": 8, "load": {"kind": "mass", "kg": 50, "basis": "total"}}],
                    "rest_between_sets": None,
                    "rest_after_exercise": {"until": "lap"},
                }
            ]
        )
    )
    expected = garmin_fixture("strength-payload-accepted.json")
    projection = project_planned_workout(plan)
    step = active_steps(projection)[0]

    assert projection.payload["sportType"] == expected["sportType"]
    assert step["endCondition"]["conditionTypeKey"] == expected["weightedStep"]["endCondition"]
    assert step["endConditionValue"] == expected["weightedStep"]["endConditionValue"]
    assert step["preferredEndConditionUnit"] == expected["weightedStep"]["preferredEndConditionUnit"]
    assert step["weightValue"] == expected["weightedStep"]["weightValue"]
    assert step["weightUnit"] == expected["weightedStep"]["weightUnit"]


def test_strength_payload_does_not_use_rejected_wire_representation_or_adapter_fields():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Squat",
                    "sets": [{"reps": 8, "load": {"kind": "mass", "kg": 50, "basis": "total"}}],
                    "rest_between_sets": None,
                    "rest_after_exercise": {"until": "lap"},
                }
            ]
        )
    )
    rejected = garmin_fixture("strength-payload-rejected.json")
    projection = project_planned_workout(plan)
    step = active_steps(projection)[0]

    assert {
        key: step.get(key)
        for key in rejected["weightedStep"]
    } != rejected["weightedStep"]
    for field in rejected["unsupportedFields"]:
        assert field not in step


def test_dragon_flag_uses_catalog_substitute_and_preserves_instruction_in_description():
    plan = planned_workout_from_dict(
        strength_plan(
            [
                {
                    "name": "Dragon Flag",
                    "garmin_name": "Reverse Crunch on a Bench",
                    "sets": [{"reps": 8, "load": {"kind": "bodyweight"}}],
                    "rest_between_sets": None,
                    "rest_after_exercise": {"until": "lap"},
                }
            ]
        )
    )
    expected = garmin_fixture("strength-payload-accepted.json")["dragonFlagStep"]
    step = active_steps(project_planned_workout(plan))[0]

    assert step["category"] == expected["category"]
    assert step["exerciseName"] == expected["exerciseName"]
    assert step["endCondition"]["conditionTypeKey"] == expected["endCondition"]
    assert step["endConditionValue"] == expected["endConditionValue"]
    assert step["preferredEndConditionUnit"] is None
    assert step["weightValue"] is None
    assert step["weightUnit"] is None
    assert "originalExerciseName" not in step
    assert all(fragment in step["description"] for fragment in expected["descriptionIncludes"])
