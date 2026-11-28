"""
Exercise mapping for translating imported exercise names to Garmin categories.
"""
import logging
from collections.abc import Mapping

from training_sync.domain.exercise_catalog import (
    is_positive_verification,
    load_packaged_exercise_catalog,
)
from training_sync.garmin.native_catalog import (
    CatalogService,
    GarminCatalog,
    NativeExerciseConflict,
    native_mapping,
)

logger = logging.getLogger(__name__)


def _routed_fitbod_map(policy: str) -> dict[str, dict[str, str]]:
    """Derive exact uppercase Fitbod routing from directional Garmin bindings."""
    result: dict[str, dict[str, str]] = {}
    for exercise in load_packaged_exercise_catalog().exercises:
        fitbod = exercise.providers.get("fitbod")
        garmin = exercise.providers.get("garmin")
        if (
            fitbod is None
            or garmin is None
            or garmin.mapping_policy != policy
            or garmin.category is None
            or garmin.enum is None
        ):
            continue
        mapping = {"category": garmin.category, "name": garmin.enum}
        for alias in (fitbod.name, *fitbod.aliases):
            key = alias.upper()
            previous = result.get(key)
            if previous is not None and previous != mapping:
                raise ValueError(f"Conflicting Garmin mapping for Fitbod name {key!r}")
            result[key] = dict(mapping)
    return result


def _catalog_import_mapping(name_upper: str) -> dict[str, str] | None:
    """Resolve source/global import names through an authorized Garmin route."""
    matches: list[tuple[str, dict[str, str]]] = []
    for exercise in load_packaged_exercise_catalog().exercises:
        garmin = exercise.providers.get("garmin")
        fitbod = exercise.providers.get("fitbod")
        if garmin is None or garmin.category is None or garmin.enum is None:
            continue
        authorized = garmin.mapping_policy == "authorized_approximation"
        verified_exact = (
            garmin.mapping_policy is None
            and garmin.equivalence == "exact"
            and is_positive_verification(garmin.verification)
        )
        if not authorized and not verified_exact:
            continue
        names = [exercise.name, *exercise.aliases]
        if fitbod is not None and fitbod.equivalence == "exact" and is_positive_verification(
            fitbod.verification
        ):
            names.extend((fitbod.name, *fitbod.aliases))
        if name_upper not in {name.upper() for name in names}:
            continue
        matches.append((exercise.key, {"category": garmin.category, "name": garmin.enum}))

    identities = {key for key, _ in matches}
    if len(identities) > 1:
        raise ValueError(f"Conflicting exact Garmin import routes for {name_upper!r}")
    return matches[0][1] if matches else None


# Public compatibility export; the TOML catalog is the sole source of truth.
FITBOD_CUSTOM_MAP = _routed_fitbod_map("legacy_override")

DEFAULT_PROBABILITY = 100.0


def get_mapping(
    fitbod_name: str,
    garmin_dict: Mapping[str, Mapping[str, str | None]] | None = None,
    *,
    native_catalog: GarminCatalog | None = None,
    catalog_service: CatalogService | None = None,
    _warn_unknown: bool = True,
) -> dict:
    """
    Get the corresponding Garmin exercise mapping for a given Fitbod exercise name.

    Args:
        fitbod_name (str): The name of the exercise from Fitbod.
        garmin_dict (dict): The loaded dictionary of Garmin exercises.

    Returns:
        dict: A dictionary containing the Garmin 'category', 'name', and 'probability'.
    """
    _validate_catalog_sources(garmin_dict, native_catalog, catalog_service)
    name_upper = fitbod_name.upper()
    if name_upper in FITBOD_CUSTOM_MAP:
        mapping = dict(FITBOD_CUSTOM_MAP[name_upper])
    elif (catalog_mapping := _catalog_import_mapping(name_upper)) is not None:
        mapping = catalog_mapping
    elif garmin_dict is not None and name_upper in garmin_dict:
        mapping = dict(garmin_dict[name_upper])
    else:
        service = catalog_service
        if native_catalog is None and garmin_dict is None:
            service = service or CatalogService()
            native_catalog = service.get().catalog
        try:
            mapping = native_mapping(fitbod_name, native_catalog) if native_catalog is not None else None
        except NativeExerciseConflict as exc:
            raise ValueError(f"Conflicting Garmin mappings for '{fitbod_name}': {exc}") from exc
        if mapping is None and service is not None:
            native_catalog = service.refresh_on_miss().catalog
            try:
                mapping = native_mapping(fitbod_name, native_catalog)
            except NativeExerciseConflict as exc:
                raise ValueError(f"Conflicting Garmin mappings for '{fitbod_name}': {exc}") from exc
        if mapping is None:
            mapping = {"category": "UNKNOWN", "name": None}
            if _warn_unknown:
                logger.warning(f"Exercise '{name_upper}' not found. Sent as UNKNOWN.")
    
    mapping["probability"] = DEFAULT_PROBABILITY
    return mapping


def _validate_catalog_sources(garmin_dict, native_catalog, catalog_service):
    supplied = sum(value is not None for value in (garmin_dict, native_catalog, catalog_service))
    if supplied > 1:
        raise ValueError("Provide exactly one Garmin catalog source")
