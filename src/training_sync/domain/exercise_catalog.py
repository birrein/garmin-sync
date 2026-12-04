"""Stable local exercise identities and provider-specific bindings."""

import re
import tomllib
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Literal


def normalize_exercise_identity(value: str) -> str:
    value = re.sub(r"[^\w\s]", " ", value.strip().removeprefix("#").lower())
    return re.sub(r"\s+", " ", value).strip()


class AmbiguousExerciseError(ValueError):
    """A provider name or identifier maps to multiple catalog identities."""

    def __init__(self, query: object, candidates: tuple["ExerciseIdentity", ...]) -> None:
        self.query = query
        self.candidates = candidates
        keys = ", ".join(exercise.key for exercise in candidates)
        super().__init__(f"Ambiguous exercise binding {query!r}: {keys}")


def is_positive_verification(value: str | None) -> bool:
    """Whether verification explicitly supports an automatic exact route."""
    return value in {"verified", "user-confirmed"}


@dataclass(frozen=True)
class ProviderBinding:
    name: str
    remote_id: int | None = None
    create_if_missing: bool = False
    aliases: tuple[str, ...] = ()
    equivalence: Literal["exact", "approximate"] = "exact"
    provenance: tuple[str, ...] = ()
    verification: str | None = None
    category: str | None = None
    enum: str | None = None
    mapping_policy: Literal["legacy_override", "authorized_approximation"] | None = None
    instructions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.equivalence not in {"exact", "approximate"}:
            raise ValueError("equivalence must be 'exact' or 'approximate'")
        if self.mapping_policy not in {None, "legacy_override", "authorized_approximation"}:
            raise ValueError(
                "mapping_policy must be 'legacy_override' or 'authorized_approximation'"
            )
        if self.mapping_policy is not None and (self.category is None or self.enum is None):
            raise ValueError("mapping_policy requires Garmin category and enum")
        if self.mapping_policy == "authorized_approximation" and self.equivalence != "approximate":
            raise ValueError("authorized_approximation requires approximate equivalence")
        if self.mapping_policy == "legacy_override" and self.equivalence != "exact":
            raise ValueError("legacy_override requires exact equivalence")


@dataclass(frozen=True)
class ExerciseIdentity:
    key: str
    name: str
    aliases: tuple[str, ...] = ()
    providers: dict[str, ProviderBinding] = field(default_factory=dict)
    provenance: tuple[str, ...] = ()
    verification: str | None = None
    execution_condition: str | None = None


@dataclass(frozen=True)
class ExerciseCatalog:
    exercises: tuple[ExerciseIdentity, ...]

    def __post_init__(self) -> None:
        seen: dict[str, str] = {}
        seen_keys: set[str] = set()
        for exercise in self.exercises:
            if exercise.key in seen_keys:
                raise ValueError(f"Duplicate exercise key '{exercise.key}'")
            seen_keys.add(exercise.key)
            for candidate in (exercise.key, exercise.name, *exercise.aliases):
                normalized = normalize_exercise_identity(candidate)
                prior = seen.get(normalized)
                if prior is not None and prior != exercise.key:
                    raise ValueError(
                        f"Duplicate exercise alias '{normalized}' maps to {prior} and {exercise.key}"
                    )
                seen[normalized] = exercise.key

    def resolve(self, name: str) -> ExerciseIdentity:
        normalized = normalize_exercise_identity(name)
        for exercise in self.exercises:
            if normalized in {
                normalize_exercise_identity(value)
                for value in (exercise.key, exercise.name, *exercise.aliases)
            }:
                return exercise
        raise KeyError(name)

    def resolve_provider(self, provider: str, remote_id: int) -> ExerciseIdentity:
        matches = tuple(
            exercise
            for exercise in self.exercises
            if (binding := exercise.providers.get(provider))
            and binding.remote_id == remote_id
            and binding.equivalence == "exact"
        )
        return _one_match((provider, remote_id), matches)

    def resolve_provider_name(
        self,
        provider: str,
        name: str,
        *,
        include_approximate: bool = False,
    ) -> ExerciseIdentity:
        normalized = normalize_exercise_identity(name)
        matches = tuple(
            exercise
            for exercise in self.exercises
            if (binding := exercise.providers.get(provider))
            and (include_approximate or binding.equivalence == "exact")
            and normalized
            in {
                normalize_exercise_identity(value)
                for value in (binding.name, *binding.aliases)
            }
        )
        return _one_match((provider, name), matches)


def _one_match(
    query: object, matches: tuple[ExerciseIdentity, ...]
) -> ExerciseIdentity:
    if not matches:
        raise KeyError(query)
    if len(matches) > 1:
        raise AmbiguousExerciseError(query, matches)
    return matches[0]


def load_exercise_catalog(path: Path) -> ExerciseCatalog:
    """Load a shared catalog TOML file without modifying it."""
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    return _catalog_from_data(data)


def load_packaged_exercise_catalog() -> ExerciseCatalog:
    """Load the catalog distributed with training-sync."""
    path = resources.files("training_sync").joinpath("data", "exercise_catalog.toml")
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    return _catalog_from_data(data)


def _catalog_from_data(data: dict[str, object]) -> ExerciseCatalog:
    if "exercises" not in data or not isinstance(data["exercises"], list):
        raise ValueError("Shared exercise catalog requires an 'exercises' array")
    _reject_unknown_fields(data, {"exercises"}, "catalog")
    for index, item in enumerate(data["exercises"]):
        _require_table(item, f"exercises[{index}]")
    return ExerciseCatalog(tuple(_exercise_from_data(item) for item in data["exercises"]))


def _exercise_from_data(data: dict[str, object]) -> ExerciseIdentity:
    context = f"exercise {data.get('key', '<unknown>')!r}"
    _reject_unknown_fields(
        data,
        {"key", "name", "aliases", "providers", "provenance", "verification", "execution_condition"},
        context,
    )
    key = _required_string(data, "key", context)
    name = _required_string(data, "name", context)
    aliases = _string_array(data, "aliases", context)
    provenance = _string_array(data, "provenance", context)
    verification = _optional_string(data, "verification", context)
    execution_condition = _optional_string(data, "execution_condition", context)

    raw_providers = data.get("providers", {})
    if not isinstance(raw_providers, dict):
        raise ValueError(f"{context} providers must be a table")  # noqa: TRY004

    providers: dict[str, ProviderBinding] = {}
    for provider_name, raw_binding in raw_providers.items():
        if not isinstance(provider_name, str) or not provider_name.strip():
            raise ValueError(f"{context} provider names must be nonblank strings")
        binding_context = f"{context} provider {provider_name!r}"
        binding = _require_table(raw_binding, binding_context)
        _reject_unknown_fields(
            binding,
            {"name", "remote_id", "create_if_missing", "aliases", "equivalence", "provenance", "verification", "category", "enum", "mapping_policy", "instructions"},
            binding_context,
        )
        binding_name = _required_string(binding, "name", binding_context)
        remote_id = binding.get("remote_id")
        if remote_id is not None and (not isinstance(remote_id, int) or isinstance(remote_id, bool)):
            raise ValueError(f"{binding_context} remote_id must be an integer")
        create_if_missing = binding.get("create_if_missing", False)
        if not isinstance(create_if_missing, bool):
            raise ValueError(  # noqa: TRY004
                f"{binding_context} create_if_missing must be a boolean"
            )
        equivalence = binding.get("equivalence", "exact")
        if not isinstance(equivalence, str) or equivalence not in {"exact", "approximate"}:
            raise ValueError(f"{binding_context} equivalence must be 'exact' or 'approximate'")
        mapping_policy = binding.get("mapping_policy")
        if mapping_policy is not None and (
            not isinstance(mapping_policy, str)
            or mapping_policy not in {"legacy_override", "authorized_approximation"}
        ):
            raise ValueError(
                "mapping_policy must be 'legacy_override' or 'authorized_approximation'"
            )
        if mapping_policy is not None and provider_name != "garmin":
            raise ValueError("mapping_policy is only supported for Garmin bindings")
        providers[provider_name] = ProviderBinding(
            name=binding_name,
            remote_id=remote_id,
            create_if_missing=create_if_missing,
            aliases=_string_array(binding, "aliases", binding_context),
            equivalence=equivalence,
            provenance=_string_array(binding, "provenance", binding_context),
            verification=_optional_string(binding, "verification", binding_context),
            category=_optional_string(binding, "category", binding_context),
            enum=_optional_string(binding, "enum", binding_context),
            mapping_policy=mapping_policy,
            instructions=_string_array(binding, "instructions", binding_context),
        )

    return ExerciseIdentity(
        key=key,
        name=name,
        aliases=aliases,
        providers=providers,
        provenance=provenance,
        verification=verification,
        execution_condition=execution_condition,
    )


def _reject_unknown_fields(data: dict[str, object], allowed: set[str], context: str) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ValueError(f"{context} has unknown field {unknown[0]!r}")


def _require_table(value: object, context: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{context} must be a table")  # noqa: TRY004
    return value


def _required_string(data: dict[str, object], field_name: str, context: str) -> str:
    value = data.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} {field_name} must be a nonblank string")
    return value


def _optional_string(data: dict[str, object], field_name: str, context: str) -> str | None:
    if field_name not in data:
        return None
    value = data[field_name]
    if not isinstance(value, str):
        raise ValueError(f"{context} {field_name} must be a string")  # noqa: TRY004
    if not value.strip():
        raise ValueError(f"{context} {field_name} must be a nonblank string")
    return value


def _string_array(data: dict[str, object], field_name: str, context: str) -> tuple[str, ...]:
    if field_name not in data:
        return ()
    value = data[field_name]
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(f"{context} {field_name} must be an array of nonblank strings")
    return tuple(value)
