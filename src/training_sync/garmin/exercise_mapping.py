"""
Exercise mapping for translating imported exercise names to Garmin categories.
"""
import json
import logging
import os

from training_sync.domain.exercise_catalog import (
    is_positive_verification,
    load_packaged_exercise_catalog,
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

def load_garmin_dict() -> dict:
    """
    Load the dictionary of Garmin exercises from a JSON file.

    Returns:
        dict: A dictionary mapping exercise names to their Garmin categories and sub-names.
    """
    dict_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'garmin_exercises.json')
    try:
        with open(dict_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
            for v in data.values():
                if v.get('name') == v.get('category'):
                    v['name'] = None
            return data
    except FileNotFoundError:
        logger.warning("garmin_exercises.json not found. Using empty dictionary.")
        return {}

def get_mapping(fitbod_name: str, garmin_dict: dict) -> dict:
    """
    Get the corresponding Garmin exercise mapping for a given Fitbod exercise name.

    Args:
        fitbod_name (str): The name of the exercise from Fitbod.
        garmin_dict (dict): The loaded dictionary of Garmin exercises.

    Returns:
        dict: A dictionary containing the Garmin 'category', 'name', and 'probability'.
    """
    name_upper = fitbod_name.upper()
    if name_upper in FITBOD_CUSTOM_MAP:
        mapping = dict(FITBOD_CUSTOM_MAP[name_upper])
    elif (catalog_mapping := _catalog_import_mapping(name_upper)) is not None:
        mapping = catalog_mapping
    elif name_upper in garmin_dict:
        mapping = dict(garmin_dict[name_upper])
    else:
        mapping = {"category": "UNKNOWN", "name": None}
        logger.warning(f"Exercise '{name_upper}' not found. Sent as UNKNOWN.")
    
    mapping["probability"] = DEFAULT_PROBABILITY
    return mapping
