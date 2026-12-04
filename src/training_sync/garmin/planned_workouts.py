"""Compile provider-neutral planned workouts into Garmin workout DTOs.

This module is deliberately an adapter boundary.  It consumes the validated
domain model, reuses the existing Garmin exercise mapping, and produces a
deterministic expanded sequence plus a compact repeat-group payload suitable
for preview and later publication.  It does not authenticate, call Garmin,
read the vault, or mutate any local training record.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from training_sync.domain.exercise_catalog import (
    ExerciseCatalog,
    ExerciseIdentity,
    ProviderBinding,
    is_positive_verification,
    load_packaged_exercise_catalog,
    normalize_exercise_identity,
)
from training_sync.domain.planned_workout import (
    LoadSpec,
    PlannedBlock,
    PlannedExercise,
    PlannedSet,
    PlannedStep,
    PlannedWorkout,
    TargetSpec,
    Termination,
    planned_workout_from_dict,
)
from training_sync.garmin.native_catalog import (
    CatalogService,
    GarminCatalog,
    NativeExerciseConflict,
    native_mapping,
)
from training_sync.garmin.workout_steps import (
    RepeatGroupLayout,
    decode_workout_steps,
)

GRAMS_PER_KG = 1000.0

GARMIN_KILOGRAM_UNIT: dict[str, Any] = {
    "unitId": 8,
    "unitKey": "kilogram",
    "factor": 1000.0,
}

_INTERNAL_STEP_FIELDS = frozenset(
    {
        "originalExerciseName",
        "garminName",
        "repetitionCount",
        "weightBasis",
        "loadKind",
        "side",
    }
)

_DEFAULT_PREFERRED_END_CONDITION_UNIT = object()


class ExerciseResolutionError(ValueError):
    """Raised when an exercise cannot be assigned one Garmin identity."""


class ExerciseResolutionConflictError(ExerciseResolutionError):
    """Raised when a normalized exercise label has incompatible mappings."""


class ProviderStepLimitError(ValueError):
    """Raised when a provider limit would require silently truncating steps."""


class StrengthRestRequiredError(ValueError):
    """Raised when a new strength prescription omits a required rest."""


@dataclass(frozen=True)
class ExerciseResolution:
    """The selected Garmin identity and the reason it won."""

    original_name: str
    selected_name: str
    mapping: dict[str, Any]
    source: str
    instructions: tuple[str, ...] = ()


@dataclass(frozen=True)
class GarminWorkoutProjection:
    """A deterministic payload plus the exact steps shown in preview."""

    payload: dict[str, Any]
    steps: tuple[dict[str, Any], ...]
    preview: str
    resolutions: tuple[ExerciseResolution, ...] = ()
    repeat_groups: tuple[RepeatGroupLayout, ...] = ()


@dataclass(frozen=True)
class _StrengthUnit:
    """One physical strength set and its following rest."""

    active_steps: tuple[dict[str, Any], ...]
    following_rest: dict[str, Any]
    exercise_index: int
    can_group: bool


_SPORT_TYPES: dict[str, dict[str, Any]] = {
    "running": {"sportTypeId": 1, "sportTypeKey": "running", "displayOrder": 1},
    "cycling": {"sportTypeId": 2, "sportTypeKey": "cycling", "displayOrder": 2},
    "strength_training": {
        "sportTypeId": 5,
        "sportTypeKey": "strength_training",
        "displayOrder": 4,
    },
}

_STEP_TYPES: dict[str, dict[str, Any]] = {
    "warmup": {"stepTypeId": 1, "stepTypeKey": "warmup", "displayOrder": 1},
    "cooldown": {"stepTypeId": 2, "stepTypeKey": "cooldown", "displayOrder": 2},
    "interval": {"stepTypeId": 3, "stepTypeKey": "interval", "displayOrder": 3},
    "recovery": {"stepTypeId": 4, "stepTypeKey": "recovery", "displayOrder": 4},
    "rest": {"stepTypeId": 5, "stepTypeKey": "rest", "displayOrder": 5},
    "repeat": {"stepTypeId": 6, "stepTypeKey": "repeat", "displayOrder": 6},
    "other": {"stepTypeId": 7, "stepTypeKey": "other", "displayOrder": 7},
}

_CONDITIONS: dict[str, dict[str, Any]] = {
    "lap": {
        "conditionTypeId": 1,
        "conditionTypeKey": "lap.button",
        "displayOrder": 1,
        "displayable": True,
    },
    "time": {
        "conditionTypeId": 2,
        "conditionTypeKey": "time",
        "displayOrder": 2,
        "displayable": True,
    },
    "distance": {
        "conditionTypeId": 3,
        "conditionTypeKey": "distance",
        "displayOrder": 3,
        "displayable": True,
    },
    "reps": {
        "conditionTypeId": 10,
        "conditionTypeKey": "reps",
        "displayOrder": 10,
        "displayable": True,
    },
    "iterations": {
        "conditionTypeId": 7,
        "conditionTypeKey": "iterations",
        "displayOrder": 7,
        "displayable": True,
    },
}

_TARGETS: dict[str, dict[str, Any]] = {
    "none": {
        "workoutTargetTypeId": 1,
        "workoutTargetTypeKey": "no.target",
        "displayOrder": 1,
    },
    "power": {
        "workoutTargetTypeId": 9,
        "workoutTargetTypeKey": "power.lap",
        "displayOrder": 9,
    },
    "pace": {
        "workoutTargetTypeId": 6,
        "workoutTargetTypeKey": "pace.zone",
        "displayOrder": 6,
    },
    "heart_rate": {
        "workoutTargetTypeId": 4,
        "workoutTargetTypeKey": "heart.rate.zone",
        "displayOrder": 4,
    },
    "cadence": {
        "workoutTargetTypeId": 3,
        "workoutTargetTypeKey": "cadence",
        "displayOrder": 3,
    },
}


def resolve_garmin_exercise(
    name: str,
    *,
    garmin_name: str | None = None,
    garmin_dict: Mapping[str, Mapping[str, Any]] | None = None,
    native_catalog: GarminCatalog | None = None,
) -> ExerciseResolution:
    """Resolve one exercise using the planned-workout precedence contract.

    The order is intentionally visible in this function:

    1. an explicit, user-authorized ``garmin_name`` is resolved against the
       catalog and bypasses generic mappings;
    2. the existing custom Garmin mapping (including its aliases) wins;
    3. a normalized exact catalog label is used.

    Fuzzy matching and automatic substitutions are not part of planned
    publication. A normalized catalog collision is accepted only when all
    candidates describe the same provider identity. With no injected catalog,
    strength resolution may fetch Garmin's public catalog; it does not
    authenticate or write remote workouts.
    """

    if garmin_dict is not None and native_catalog is not None:
        raise ValueError("Provide exactly one Garmin catalog source")
    catalog = garmin_dict
    shared_catalog = load_packaged_exercise_catalog()
    if garmin_name is not None:
        service = None
        if native_catalog is None and catalog is None:
            service = CatalogService()
            native_catalog = service.get().catalog
        try:
            mapping = _resolve_catalog_label(garmin_name, catalog, native_catalog=native_catalog)
        except ExerciseResolutionConflictError:
            raise
        except ExerciseResolutionError:
            if service is None:
                raise
            native_catalog = service.refresh_on_miss().catalog
            mapping = _resolve_catalog_label(garmin_name, catalog, native_catalog=native_catalog)
        instructions = _matching_authorized_instructions(name, mapping, shared_catalog)
        return ExerciseResolution(
            name, garmin_name, mapping, "explicit_garmin_name", instructions
        )

    custom = _resolve_custom_mapping(name, shared_catalog)
    if custom is not None:
        return ExerciseResolution(name, name, custom, "existing_mapping")

    routed = _resolve_catalog_route(name, shared_catalog)
    if routed is not None:
        _, binding = routed
        authorized = binding.mapping_policy == "authorized_approximation"
        return ExerciseResolution(
            name,
            binding.name,
            {"category": binding.category, "name": binding.enum},
            "authorized_approximation" if authorized else "catalog",
            binding.instructions if authorized else (),
        )

    service = None
    if native_catalog is None and catalog is None:
        service = CatalogService()
        native_catalog = service.get().catalog
    if native_catalog is not None:
        mapping = _planned_native_mapping(name, native_catalog)
        if mapping is not None:
            return ExerciseResolution(name, name, mapping, "catalog")
        if service is not None:
            native_catalog = service.refresh_on_miss().catalog
            mapping = _planned_native_mapping(name, native_catalog)
            if mapping is not None:
                return ExerciseResolution(name, name, mapping, "catalog")
    if catalog is not None:
        candidates = _catalog_candidates(name, catalog)
        if candidates:
            return ExerciseResolution(name, name, _unique_mapping(candidates, name), "catalog")

    raise ExerciseResolutionError(
        f"Exercise '{name}' has no unambiguous Garmin mapping; "
        "provide an explicit garmin_name if a substitute is intended"
    )


def project_planned_workout(
    workout: PlannedWorkout | Mapping[str, Any],
    *,
    garmin_dict: Mapping[str, Mapping[str, Any]] | None = None,
    max_steps: int | None = None,
    catalog_service: CatalogService | None = None,
) -> GarminWorkoutProjection:
    """Compile a plan; strength lookup may fetch public data without login.

    The only possible network access is the unauthenticated public exercise
    catalog lookup for strength plans. It may write the local catalog cache,
    but never authenticates or writes a remote workout.
    """

    if garmin_dict is not None and catalog_service is not None:
        raise ValueError("Provide exactly one Garmin catalog source")
    if isinstance(workout, Mapping):
        workout = planned_workout_from_dict(dict(workout))
    if workout.sport not in _SPORT_TYPES:
        raise ValueError(f"unsupported Garmin sport '{workout.sport}'")

    native_catalog = None
    operation_resolutions = None
    if workout.sport == "strength_training" and garmin_dict is None and workout.exercises:
        service = catalog_service or CatalogService()
        native_catalog = service.get().catalog

        def resolve_all() -> tuple[list[ExerciseResolution | None], ExerciseResolutionError | None]:
            results: list[ExerciseResolution | None] = []
            first_missing = None
            for exercise in workout.exercises:
                try:
                    results.append(resolve_garmin_exercise(
                        exercise.name, garmin_name=exercise.garmin_name,
                        native_catalog=native_catalog,
                    ))
                except ExerciseResolutionConflictError:
                    raise
                except ExerciseResolutionError as exc:
                    results.append(None)
                    first_missing = first_missing or exc
            return results, first_missing

        operation_resolutions, missing = resolve_all()
        if missing is not None:
            native_catalog = service.refresh_on_miss().catalog
            operation_resolutions, missing = resolve_all()
            if missing is not None:
                raise missing
    catalog = garmin_dict
    raw_steps: list[dict[str, Any]] = []
    resolutions: list[ExerciseResolution] = []
    strength_units: list[_StrengthUnit] = []
    payload_prefix: list[dict[str, Any]] = []

    if workout.sport == "strength_training":
        _validate_strength_rests(workout)
        if workout.warmup is not None:
            warmup_step = _endurance_step(
                workout.warmup,
                order=0,
                step_type=workout.warmup.role,
                description=workout.warmup.description or "Warm-up",
                preferred_end_condition_unit=None,
            )
            raw_steps.append(warmup_step)
            payload_prefix.append(warmup_step)
        for index, exercise in enumerate(workout.exercises):
            resolution = (
                operation_resolutions[index]
                if operation_resolutions is not None
                else resolve_garmin_exercise(
                    exercise.name,
                    garmin_name=exercise.garmin_name,
                    garmin_dict=catalog,
                    native_catalog=native_catalog,
                )
            )
            assert resolution is not None
            resolutions.append(resolution)
            next_name = (
                workout.exercises[index + 1].name
                if index + 1 < len(workout.exercises)
                else None
            )
            _append_strength_exercise(
                raw_steps,
                exercise,
                resolution,
                next_name=next_name,
                exercise_index=index,
                units=strength_units,
            )
    else:
        if workout.warmup is not None:
            raw_steps.append(
                _endurance_step(
                    workout.warmup,
                    order=0,
                    step_type="warmup",
                    description=workout.warmup.description or "Warm-up",
                )
            )
        for block in workout.blocks:
            for _ in range(block.repeat):
                for step in block.steps:
                    description = _endurance_description(step, block)
                    raw_steps.append(
                        _endurance_step(
                            step,
                            order=0,
                            step_type=_step_type_for_role(step.role),
                            description=description,
                        )
                    )

    if max_steps is not None and len(raw_steps) > max_steps:
        raise ProviderStepLimitError(
            f"Garmin provider step limit {max_steps} exceeded by "
            f"complete plan ({len(raw_steps)} steps); no steps were truncated"
        )

    steps = tuple(_reorder_steps(raw_steps))
    if workout.sport == "strength_training":
        payload_steps = _reorder_payload_steps(
            payload_prefix + _compact_strength_units(strength_units)
        )
    else:
        payload_steps = _reorder_payload_steps(raw_steps)
    sport_type = dict(_SPORT_TYPES[workout.sport])
    description = _workout_description(workout)
    payload: dict[str, Any] = {
        "workoutName": workout.name,
        "sportType": sport_type,
        "estimatedDurationInSecs": _estimated_duration(steps),
        "workoutSegments": [
            {
                "segmentOrder": 1,
                "sportType": dict(sport_type),
                "workoutSteps": payload_steps,
            }
        ],
        "description": description,
    }
    layout = decode_workout_steps(payload).repeat_groups
    return GarminWorkoutProjection(
        payload=payload,
        steps=steps,
        preview=_preview(workout, steps, resolutions, repeat_groups=layout),
        resolutions=tuple(resolutions),
        repeat_groups=layout,
    )


def build_garmin_workout_payload(
    workout: PlannedWorkout,
    *,
    garmin_dict: Mapping[str, Mapping[str, Any]] | None = None,
    max_steps: int | None = None,
) -> dict[str, Any]:
    """Compatibility helper returning only the projected Garmin payload."""

    return project_planned_workout(
        workout, garmin_dict=garmin_dict, max_steps=max_steps
    ).payload


def flatten_planned_workout(
    workout: PlannedWorkout,
    *,
    garmin_dict: Mapping[str, Mapping[str, Any]] | None = None,
    max_steps: int | None = None,
) -> tuple[dict[str, Any], ...]:
    """Return the exact flat executable sequence used by the projection."""

    return project_planned_workout(
        workout, garmin_dict=garmin_dict, max_steps=max_steps
    ).steps


def _append_strength_exercise(
    target: list[dict[str, Any]],
    exercise: PlannedExercise,
    resolution: ExerciseResolution,
    *,
    next_name: str | None,
    exercise_index: int,
    units: list[_StrengthUnit],
) -> None:
    separate_sides = bool(exercise.sides)
    for set_index, planned_set in enumerate(exercise.sets):
        active_steps: list[dict[str, Any]] = []
        if separate_sides:
            for side_index, side in enumerate(exercise.sides):
                active_steps.append(
                    _strength_step(
                        planned_set,
                        exercise,
                        resolution,
                        order=0,
                        side=side,
                        both_sides=False,
                    )
                )
                if (
                    side_index + 1 < len(exercise.sides)
                    and exercise.rest_between_sides is not None
                ):
                    active_steps.append(
                        _rest_step(
                            exercise.rest_between_sides,
                            order=0,
                            description=(
                                f"Rest {_format_number(exercise.rest_between_sides.value)} "
                                f"seconds between sides of {exercise.name}"
                                if exercise.rest_between_sides.until == "time"
                                else f"Manual rest between sides of {exercise.name}"
                            ),
                        )
                    )
        else:
            both_sides = planned_set.load.basis == "per_hand"
            active_steps.append(
                _strength_step(
                    planned_set,
                    exercise,
                    resolution,
                    order=0,
                    side="both" if both_sides else None,
                    both_sides=both_sides,
                )
            )
        rest = (
            exercise.rest_between_sets
            if set_index + 1 < len(exercise.sets)
            else exercise.rest_after_exercise
        )
        if rest is None:
            raise StrengthRestRequiredError(
                f"explicit timed or manual rest is required at "
                f"exercises[{exercise_index}].rest_after_exercise"
            )
        following_rest = _rest_step(
            rest,
            order=0,
            description=_rest_description(
                rest,
                exercise.name,
                next_name=next_name,
            ),
        )
        target.extend(active_steps)
        target.append(following_rest)
        units.append(
            _StrengthUnit(
                active_steps=tuple(active_steps),
                following_rest=following_rest,
                exercise_index=exercise_index,
                can_group=(
                    not separate_sides and planned_set.termination.until == "reps"
                ),
            )
        )


def _validate_strength_rests(workout: PlannedWorkout) -> None:
    """Require an explicit rest after every physical set for new writes."""

    for index, exercise in enumerate(workout.exercises):
        path = f"exercises[{index}]"
        if len(exercise.sets) > 1 and exercise.rest_between_sets is None:
            raise StrengthRestRequiredError(
                f"explicit timed or manual rest is required at "
                f"{path}.rest_between_sets; null or undefined rests are not "
                "accepted for new strength writes"
            )
        if exercise.rest_after_exercise is None:
            raise StrengthRestRequiredError(
                f"explicit timed or manual rest is required at "
                f"{path}.rest_after_exercise; null or undefined rests are not "
                "accepted for new strength writes"
            )
        if exercise.sides and exercise.rest_between_sides is None:
            raise StrengthRestRequiredError(
                f"explicit timed or manual rest is required at "
                f"{path}.rest_between_sides; null or undefined rests are not "
                "accepted for new strength writes"
            )


def _compact_strength_units(units: list[_StrengthUnit]) -> list[dict[str, Any]]:
    """Compact maximal eligible runs while preserving every unit's rest."""

    result: list[dict[str, Any]] = []
    index = 0
    group_index = 0
    while index < len(units):
        unit = units[index]
        if not unit.can_group:
            result.extend(_flatten_strength_unit(unit))
            index += 1
            continue

        signature = _strength_unit_signature(unit)
        end = index + 1
        while end < len(units):
            candidate = units[end]
            candidate_signature = _strength_unit_signature(candidate)
            if not candidate.can_group or candidate_signature[:2] != signature[:2]:
                break
            if candidate_signature[2] != signature[2]:
                # Only the last set of this exercise may replace the repeated
                # inter-set rest with an explicit transition/terminal rest.
                if (
                    end + 1 < len(units)
                    and units[end + 1].exercise_index == unit.exercise_index
                ):
                    break
                end += 1
                break
            end += 1
        if end - index >= 2:
            group_index += 1
            skip_last_rest = (
                _semantic_step_signature(units[end - 1].following_rest) != signature[2]
            )
            result.append(
                _repeat_group(
                    units[index:end],
                    group_index=group_index,
                    skip_last_rest=skip_last_rest,
                )
            )
            if skip_last_rest:
                result.append(deepcopy(units[end - 1].following_rest))
        else:
            result.extend(_flatten_strength_unit(unit))
        index = end
    return result


def _flatten_strength_unit(unit: _StrengthUnit) -> list[dict[str, Any]]:
    return [
        *[deepcopy(step) for step in unit.active_steps],
        deepcopy(unit.following_rest),
    ]


def _strength_unit_signature(unit: _StrengthUnit) -> tuple[int, str, str]:
    if len(unit.active_steps) != 1:
        return (unit.exercise_index, "not-groupable", "not-groupable")
    return (
        unit.exercise_index,
        _semantic_step_signature(unit.active_steps[0]),
        _semantic_step_signature(unit.following_rest),
    )


def _semantic_step_signature(step: Mapping[str, Any]) -> str:
    semantic = {
        key: value
        for key, value in step.items()
        if key not in {"stepOrder", "childStepId"}
    }
    return json.dumps(semantic, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _repeat_group(
    units: list[_StrengthUnit],
    *,
    group_index: int,
    skip_last_rest: bool = False,
) -> dict[str, Any]:
    first = units[0]
    if len(first.active_steps) != 1:
        raise ValueError("only one-step strength units can be grouped")
    child_id = group_index * 2 - 1
    active = deepcopy(first.active_steps[0])
    rest = deepcopy(first.following_rest)
    active["childStepId"] = child_id
    rest["childStepId"] = child_id + 1
    iterations = len(units)
    condition = dict(_CONDITIONS["iterations"])
    return {
        "type": "RepeatGroupDTO",
        "stepOrder": 0,
        "stepType": dict(_STEP_TYPES["repeat"]),
        "childStepId": child_id,
        "description": f"{iterations} sets: {active.get('description', '')}".strip(),
        "endCondition": condition,
        "endConditionValue": iterations,
        "numberOfIterations": iterations,
        "skipLastRestStep": skip_last_rest,
        "workoutSteps": [active, rest],
    }


def _reorder_payload_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Assign globally unique deterministic orders to parents and children."""

    result: list[dict[str, Any]] = []
    order = 1
    for step in steps:
        copied = _provider_safe_step(step)
        copied["stepOrder"] = order
        order += 1
        if copied.get("type") == "RepeatGroupDTO":
            children = copied.get("workoutSteps")
            if not isinstance(children, list):
                raise ValueError("generated repeat group has no child steps")
            reordered_children: list[dict[str, Any]] = []
            for child in children:
                child_copy = deepcopy(child)
                child_copy["stepOrder"] = order
                order += 1
                reordered_children.append(child_copy)
            copied["workoutSteps"] = reordered_children
        result.append(copied)
    return result


def _strength_step(
    planned_set: PlannedSet,
    exercise: PlannedExercise,
    resolution: ExerciseResolution,
    *,
    order: int,
    side: str | None,
    both_sides: bool,
) -> dict[str, Any]:
    termination = planned_set.termination
    mapping = resolution.mapping
    description_parts = [exercise.name]
    if planned_set.role == "warmup":
        description_parts.append("Warm-up / approximation set")
    if resolution.source == "explicit_garmin_name":
        description_parts.append(f"(Garmin: {resolution.selected_name})")
    if resolution.instructions:
        description_parts.extend(resolution.instructions)
    if planned_set.description:
        description_parts.append(planned_set.description)
    if exercise.description:
        description_parts.append(exercise.description)
    description_parts.append(_load_description(planned_set.load))
    description_parts.append(_termination_description(termination))
    if side is not None and side != "both":
        description_parts.append(f"{side} side")
    elif both_sides:
        description_parts.append("complete both sides before ending the set")

    step = _base_step(
        order=order,
        step_type="warmup" if planned_set.role == "warmup" else "interval",
        termination=termination,
        description="; ".join(part for part in description_parts if part),
        preferred_end_condition_unit=None,
    )
    step.update(
        {
            "category": mapping.get("category"),
            "exerciseName": mapping.get("name"),
            "weightValue": _weight_value(planned_set.load),
            "weightUnit": _weight_unit(planned_set.load),
        }
    )
    if side is not None:
        step["side"] = side
    return step


def _rest_step(
    termination: Termination,
    *,
    order: int,
    description: str,
) -> dict[str, Any]:
    step = _base_step(
        order=order,
        step_type="rest",
        termination=termination,
        description=description,
        preferred_end_condition_unit=None,
    )
    step.update(
        {
            "category": None,
            "exerciseName": None,
            "weightValue": None,
            "weightUnit": None,
        }
    )
    return step


def _endurance_step(
    planned_step: PlannedStep,
    *,
    order: int,
    step_type: str,
    description: str,
    preferred_end_condition_unit: str | None | object = _DEFAULT_PREFERRED_END_CONDITION_UNIT,
) -> dict[str, Any]:
    step = _base_step(
        order=order,
        step_type=step_type,
        termination=planned_step.termination,
        description=description,
        target=planned_step.target,
        preferred_end_condition_unit=preferred_end_condition_unit,
    )
    step.update(
        {
            "category": "CARDIO",
            "exerciseName": None,
            "weightValue": None,
            "weightUnit": None,
        }
    )
    return step


def _base_step(
    *,
    order: int,
    step_type: str,
    termination: Termination,
    description: str,
    target: TargetSpec | None = None,
    preferred_end_condition_unit: str | None | object = _DEFAULT_PREFERRED_END_CONDITION_UNIT,
) -> dict[str, Any]:
    if step_type not in _STEP_TYPES:
        raise ValueError(f"unsupported Garmin step role '{step_type}'")
    condition = dict(_CONDITIONS[termination.until])
    target_data = _target_data(target)
    preferred_unit = (
        termination.unit
        if preferred_end_condition_unit is _DEFAULT_PREFERRED_END_CONDITION_UNIT
        else preferred_end_condition_unit
    )
    return {
        "type": "ExecutableStepDTO",
        "stepOrder": order,
        "stepType": dict(_STEP_TYPES[step_type]),
        "childStepId": None,
        "description": description,
        "endCondition": condition,
        "endConditionValue": _provider_value(termination),
        "preferredEndConditionUnit": preferred_unit,
        "endConditionCompare": None,
        "targetType": target_data["targetType"],
        "targetValueOne": target_data["targetValueOne"],
        "targetValueTwo": target_data["targetValueTwo"],
        "targetValueUnit": target_data["targetValueUnit"],
    }


def _target_data(target: TargetSpec | None) -> dict[str, Any]:
    if target is None:
        return {
            "targetType": dict(_TARGETS["none"]),
            "targetValueOne": None,
            "targetValueTwo": None,
            "targetValueUnit": None,
        }
    return {
        "targetType": dict(_TARGETS[target.kind]),
        "targetValueOne": _number_or_int(target.lower),
        "targetValueTwo": _number_or_int(target.upper),
        "targetValueUnit": target.unit,
    }


def _reorder_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for order, step in enumerate(steps, start=1):
        copied = _provider_safe_step(step)
        copied["stepOrder"] = order
        result.append(copied)
    return result


def _provider_safe_step(step: Mapping[str, Any]) -> dict[str, Any]:
    """Remove adapter-only fields, including from supported nested children."""

    copied: dict[str, Any] = {}
    for key, value in step.items():
        if key in _INTERNAL_STEP_FIELDS:
            continue
        if key == "workoutSteps" and isinstance(value, list):
            copied[key] = [
                _provider_safe_step(child)
                for child in value
                if isinstance(child, Mapping)
            ]
            continue
        copied[key] = deepcopy(value)
    return copied


def _resolve_custom_mapping(
    name: str, catalog: ExerciseCatalog
) -> dict[str, Any] | None:
    normalized_name = _normalize_garmin_label(name)
    matches = [
        exercise.providers["garmin"]
        for exercise in catalog.exercises
        if (source := exercise.providers.get("fitbod"))
        and (target := exercise.providers.get("garmin"))
        and target.mapping_policy == "legacy_override"
        and any(
            _normalize_garmin_label(alias) == normalized_name
            for alias in (source.name, *source.aliases)
        )
    ]
    if not matches:
        return None
    return _unique_mapping(
        [{"category": binding.category, "name": binding.enum} for binding in matches],
        name,
    )


def _eligible_catalog_routes(
    name: str, catalog: ExerciseCatalog, *, reject_ambiguous_source: bool = False
) -> list[tuple[ExerciseIdentity, ProviderBinding]]:
    """Collect policy-eligible routes from a global identity or verified source name."""
    global_key: str | None
    try:
        global_key = catalog.resolve(name).key
    except KeyError:
        global_key = None

    normalized = normalize_exercise_identity(name)
    candidates: dict[str, ExerciseIdentity] = {}
    for exercise in catalog.exercises:
        source = exercise.providers.get("fitbod")
        provider_match = bool(
            source
            and source.equivalence == "exact"
            and is_positive_verification(source.verification)
            and normalized
            in {normalize_exercise_identity(value) for value in (source.name, *source.aliases)}
        )
        if exercise.key == global_key or provider_match:
            candidates[exercise.key] = exercise

    if reject_ambiguous_source and len(candidates) > 1:
        rendered = ", ".join(sorted(candidates))
        raise ExerciseResolutionConflictError(
            f"Exercise '{name}' has conflicting Garmin mappings: {rendered}"
        )

    routes = []
    for exercise in candidates.values():
        binding = exercise.providers.get("garmin")
        if binding is None or binding.category is None or binding.enum is None:
            continue
        if binding.mapping_policy == "authorized_approximation" or (
            binding.mapping_policy is None
            and binding.equivalence == "exact"
            and is_positive_verification(binding.verification)
        ):
            routes.append((exercise, binding))
    return routes


def _resolve_catalog_route(
    name: str, catalog: ExerciseCatalog
) -> tuple[ExerciseIdentity, ProviderBinding] | None:
    routed = _eligible_catalog_routes(name, catalog, reject_ambiguous_source=True)
    return routed[0] if routed else None


def _matching_authorized_instructions(
    name: str, mapping: Mapping[str, Any], catalog: ExerciseCatalog
) -> tuple[str, ...]:
    """Resolve explicit-destination metadata through the same eligible route set."""
    candidates = [
        (exercise, binding)
        for exercise, binding in _eligible_catalog_routes(name, catalog)
        if _normalize_garmin_label(str(mapping.get("category", "")))
        == _normalize_garmin_label(str(binding.category or ""))
        and _normalize_garmin_label(str(mapping.get("name", "")))
        == _normalize_garmin_label(str(binding.enum or ""))
    ]
    if len(candidates) > 1:
        rendered = ", ".join(sorted(exercise.key for exercise, _ in candidates))
        raise ExerciseResolutionConflictError(
            f"Exercise '{name}' has conflicting Garmin mappings for explicit destination: {rendered}"
        )
    if candidates and candidates[0][1].mapping_policy == "authorized_approximation":
        return candidates[0][1].instructions
    return ()


def _planned_native_mapping(label: str, catalog: GarminCatalog) -> dict[str, Any] | None:
    try:
        return native_mapping(label, catalog)
    except NativeExerciseConflict as exc:
        raise ExerciseResolutionConflictError(f"Exercise '{label}' has {exc}") from exc


def _resolve_catalog_label(
    label: str,
    catalog: Mapping[str, Mapping[str, Any]] | None,
    *,
    native_catalog: GarminCatalog | None = None,
) -> dict[str, Any]:
    mapping = _planned_native_mapping(label, native_catalog) if native_catalog is not None else None
    if mapping is not None:
        return mapping
    candidates = _catalog_candidates(label, catalog, include_provider_names=True) if catalog is not None else []
    if not candidates:
        raise ExerciseResolutionError(
            f"Explicit garmin_name '{label}' is not present in the Garmin catalog"
        )
    return _unique_mapping(candidates, label)


def _catalog_candidates(
    label: str,
    catalog: Mapping[str, Mapping[str, Any]],
    *,
    include_provider_names: bool = True,
) -> list[dict[str, Any]]:
    normalized = _normalize_garmin_label(label)
    candidates: list[dict[str, Any]] = []
    for catalog_name, raw_mapping in catalog.items():
        if not isinstance(catalog_name, str) or not isinstance(raw_mapping, Mapping):
            continue
        names = [catalog_name]
        provider_name = raw_mapping.get("name")
        if include_provider_names and isinstance(provider_name, str):
            names.append(provider_name)
        if any(_normalize_garmin_label(value) == normalized for value in names):
            candidates.append(_without_probability(raw_mapping))
    return candidates


def _unique_mapping(
    candidates: list[Mapping[str, Any]],
    label: str,
) -> dict[str, Any]:
    identities = {
        (
            _normalize_garmin_label(str(candidate.get("category", ""))),
            _normalize_garmin_label(str(candidate.get("name", ""))),
        )
        for candidate in candidates
    }
    if len(identities) != 1:
        rendered = ", ".join(
            f"{category}/{name}" for category, name in sorted(identities, key=str)
        )
        raise ExerciseResolutionConflictError(
            f"Exercise '{label}' has conflicting Garmin mappings: {rendered}"
        )
    # The catalog contains pairs such as a human label and its enum spelling.
    # They are one provider identity after normalization; prefer the enum
    # spelling because Garmin workout DTOs use that value for exerciseName.
    preferred = sorted(
        candidates,
        key=lambda candidate: (
            0
            if not _looks_like_provider_enum(candidate.get("name"))
            else -1
        ),
    )
    return dict(preferred[0])


def _looks_like_provider_enum(value: Any) -> bool:
    return isinstance(value, str) and (
        value == value.upper() or "_" in value
    )


def _normalize_garmin_label(value: str) -> str:
    """Normalize human and Garmin enum spellings to one comparison label."""

    return normalize_exercise_identity(value.replace("_", " "))


def _step_type_for_role(role: str) -> str:
    if role == "work":
        return "interval"
    return role


def _without_probability(mapping: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in mapping.items() if key != "probability"}


def _weight_value(load: LoadSpec) -> float | None:
    if load.kind == "bodyweight":
        return None
    if load.kg is None:
        raise ValueError("mass load is missing kilograms")
    return _number_or_int(load.kg)


def _weight_unit(load: LoadSpec) -> dict[str, Any] | None:
    if load.kind == "bodyweight":
        return None
    if load.kg is None:
        raise ValueError("mass load is missing kilograms")
    return dict(GARMIN_KILOGRAM_UNIT)


def _provider_value(termination: Termination) -> float | int | None:
    if termination.value is None:
        return None
    return _number_or_int(termination.value)


def _number_or_int(value: float) -> float | int:
    return int(value) if float(value).is_integer() else float(value)


def _estimated_duration(steps: tuple[dict[str, Any], ...]) -> int:
    total = 0.0
    for step in steps:
        if step["endCondition"]["conditionTypeKey"] == "time":
            total += float(step["endConditionValue"] or 0)
    return max(0, math.ceil(total))


def _workout_description(workout: PlannedWorkout) -> str:
    parts = [f"training-sync plan {workout.key}"]
    if workout.context:
        parts.append(f"context: {workout.context}")
    return " | ".join(parts)


def _endurance_description(step: PlannedStep, block: PlannedBlock) -> str:
    parts = [step.role]
    if step.label:
        parts.append(step.label)
    if block.description:
        parts.append(block.description)
    parts.append(_termination_description(step.termination))
    if step.target is not None:
        parts.append(_target_description(step.target))
    if step.description:
        parts.append(step.description)
    return "; ".join(parts)


def _rest_description(
    termination: Termination,
    exercise_name: str,
    *,
    next_name: str | None,
) -> str:
    if termination.until == "time":
        duration = f"{_format_number(termination.value)} seconds"
    else:
        duration = "manual lap"
    if next_name is not None:
        return f"Rest {duration} before {next_name}"
    return f"Rest {duration} after {exercise_name}"


def _termination_description(termination: Termination) -> str:
    if termination.until == "reps":
        return f"{_format_number(termination.value)} reps"
    if termination.until == "time":
        return f"{_format_number(termination.value)} seconds"
    if termination.until == "distance":
        return f"{_format_number(termination.value)} meters"
    return "manual lap"


def _load_description(load: LoadSpec) -> str:
    if load.kind == "bodyweight":
        return "bodyweight"
    assert load.kg is not None
    basis = "per hand" if load.basis == "per_hand" else "total"
    return f"{_format_number(load.kg)} kg {basis}"


def _target_description(target: TargetSpec) -> str:
    if target.lower == target.upper:
        value = _format_number(target.lower)
    else:
        value = f"{_format_number(target.lower)}-{_format_number(target.upper)}"
    return f"target {value} {target.unit}"


def _format_number(value: float | None) -> str:
    if value is None:
        return "?"
    return str(_number_or_int(float(value)))


def _preview(
    workout: PlannedWorkout,
    steps: tuple[dict[str, Any], ...],
    resolutions: list[ExerciseResolution],
    *,
    repeat_groups: tuple[RepeatGroupLayout, ...] = (),
) -> str:
    lines = [f"{workout.name} [{workout.sport}] — {len(steps)} steps"]
    if workout.context:
        lines.append(f"Context: {workout.context}")
    if repeat_groups:
        lines.append(
            "Repeat groups: "
            + "; ".join(
                f"{group.iterations} iterations "
                f"(skipLastRestStep={'true' if group.skip_last_rest_step else 'false'})"
                for group in repeat_groups
            )
        )
    for step in steps:
        condition = step["endCondition"]["conditionTypeKey"]
        value = step["endConditionValue"]
        if condition == "lap.button":
            termination = "manual lap"
        else:
            unit = step.get("preferredEndConditionUnit") or {
                "reps": "reps",
                "time": "seconds",
                "distance": "meters",
            }.get(condition, "")
            termination = f"{_format_number(value)} {unit}".rstrip()
        target = step.get("targetValueUnit")
        if target:
            lower = step.get("targetValueOne")
            upper = step.get("targetValueTwo")
            target_value = (
                _format_number(lower)
                if lower == upper
                else f"{_format_number(lower)}-{_format_number(upper)}"
            )
            target_text = f"; target {target_value} {target}"
        else:
            target_text = ""
        lines.append(
            f"{step['stepOrder']}. {step['stepType']['stepTypeKey']}: "
            f"{step['description']} [{termination}{target_text}]"
        )
    if resolutions:
        lines.append(
            "Mappings: "
            + ", ".join(
                f"{item.original_name} -> {item.mapping.get('category')}/"
                f"{item.mapping.get('name')} ({item.source})"
                for item in resolutions
            )
        )
    return "\n".join(lines)


# Names used by earlier callers while the adapter was being introduced.
build_planned_workout_payload = build_garmin_workout_payload
compile_planned_workout = project_planned_workout
