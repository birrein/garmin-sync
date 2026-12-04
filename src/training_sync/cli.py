"""Command-line interface for training-sync."""

import argparse
import json
import os
import secrets
import sys
import webbrowser
from collections.abc import Sequence
from dataclasses import asdict
from datetime import date as calendar_date
from datetime import time as clock_time
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as distribution_version
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs, urlparse

from training_sync.config import (
    load_intervals_api_key,
    load_weightxreps_user_id,
    vault_root,
    weightxreps_exercise_mapping_path,
    weightxreps_token_path,
)
from training_sync.domain.planned_workout import planned_workout_from_dict
from training_sync.garmin.auth import get_client
from training_sync.garmin.fetch import fetch_and_print_activities
from training_sync.garmin.import_strength import parse_workout, push_workout
from training_sync.garmin.native_catalog import (
    EXERCISES_URL,
    TRANSLATIONS_URL,
    CatalogError,
    CatalogService,
)
from training_sync.garmin.nutrition import log_foods, parse_food_item
from training_sync.garmin.planned_workouts import project_planned_workout
from training_sync.garmin.weight import print_weight_tag
from training_sync.intervals.client import IntervalsClient, IntervalsError
from training_sync.use_cases.manage_planned_workouts import (
    delete_workout,
    duplicate_workout,
    list_calendar,
    list_workouts,
    move_calendar_workout,
    read_workout,
    remove_calendar_workout,
    replace_calendar_workout,
    schedule_calendar_workout,
    update_workout,
)
from training_sync.use_cases.publish_workout import publish_workout
from training_sync.use_cases.sync_day import SyncDependencies, sync_day
from training_sync.use_cases.weightxreps_preview import (
    preview_weightxreps_day_from_vault,
)
from training_sync.use_cases.weightxreps_push import push_weightxreps_day
from training_sync.weightxreps.auth import (
    TokenSet,
    build_authorization_url,
    exchange_code_for_tokens,
    generate_pkce_pair,
    load_tokens,
    refresh_access_token,
    save_tokens,
)
from training_sync.weightxreps.client import WeightxRepsClient
from training_sync.weightxreps.exercise_mapping import (
    add_alias_mapping,
    add_create_mapping,
    load_exercise_mappings,
)
from training_sync.weightxreps.exercise_resolution import ExerciseResolutionRequired

WEIGHTXREPS_CLIENT_ID = "training-sync"
WEIGHTXREPS_REDIRECT_URI = "http://127.0.0.1:8765/callback"
WEIGHTXREPS_SCOPE = "jread,jwrite"
WEIGHTXREPS_WEB_ORIGIN = "https://weightxreps.net"
WEIGHTXREPS_AUTH_TIMEOUT = 180
WEIGHTXREPS_CALLBACK_NAVIGATION_TIMEOUT = 3

def main(argv: Sequence[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = _build_parser()
    args = parser.parse_args(argv)
    _dispatch(args, parser)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=_program_name(),
        description="Sync training data across Garmin, Obsidian, and Weight x Reps.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {_distribution_version()}",
    )
    _add_modern_subcommands(parser)
    return parser


def _distribution_version() -> str:
    try:
        return distribution_version("training-sync")
    except PackageNotFoundError:
        return "unknown"


def _add_modern_subcommands(parser: argparse.ArgumentParser) -> None:
    subparsers = parser.add_subparsers(dest="command")
    sync_parser = subparsers.add_parser("sync", help="Sync one date across Garmin, vault, and Weight x Reps")
    sync_parser.add_argument("date", type=_iso_date)
    sync_parser.add_argument("--yes", action="store_true", help="Replace existing daily and Weight x Reps content")

    garmin = subparsers.add_parser("garmin", help="Garmin Connect commands")
    garmin_subparsers = garmin.add_subparsers(dest="garmin_command")

    garmin_fetch = garmin_subparsers.add_parser("fetch", help="Fetch Garmin activities")
    garmin_fetch.add_argument("date")

    garmin_weight = garmin_subparsers.add_parser("weight", help="Print Garmin body-weight tag")
    garmin_weight.add_argument("date")

    garmin_exercises = garmin_subparsers.add_parser(
        "exercises", help="Inspect and refresh Garmin's public exercise catalog (no Garmin login)"
    )
    garmin_exercise_subparsers = garmin_exercises.add_subparsers(
        dest="garmin_exercise_command", required=True
    )
    garmin_exercise_subparsers.add_parser("refresh", help="Force-refresh the local Garmin exercise catalog")
    garmin_exercise_subparsers.add_parser("status", help="Read local Garmin exercise catalog cache status")

    garmin_food = garmin_subparsers.add_parser("food-log", help="Preview or log Garmin food entries")
    garmin_food.add_argument("date", type=_iso_date)
    garmin_food.add_argument("time", type=_iso_time, help="Garmin account-local meal time in HH:MM or HH:MM:SS")
    garmin_food.add_argument("--item", action="append", required=True,
                             metavar="FOOD[@FOOD_ID]=AMOUNT [UNIT]",
                             help="Food and amount; append @FOOD_ID to select an exact catalog item")
    garmin_food.add_argument("--yes", action="store_true", help="Add foods to Garmin after preview checks")

    garmin_import = garmin_subparsers.add_parser("import-strength", help="Import strength JSON to Garmin")
    garmin_import.add_argument("json_file")

    workout = garmin_subparsers.add_parser("workout", help="Manage planned Garmin workout templates")
    workout_subparsers = workout.add_subparsers(dest="workout_command")
    workout_preview = workout_subparsers.add_parser(
        "preview",
        help="Preview; strength may access Garmin's public catalog, non-strength stays offline",
        description=(
            "Non-strength preview remains offline. Strength preview may access "
            "Garmin's public catalog without Garmin login."
        ),
    )
    workout_preview.add_argument("json_file")
    workout_create = workout_subparsers.add_parser("create", help="Create and optionally schedule a workout")
    workout_create.add_argument("json_file")
    workout_create.add_argument("--date", dest="schedule_date", type=_iso_date)
    workout_create.add_argument("--yes", action="store_true")
    workout_list = workout_subparsers.add_parser("list", help="List workout templates")
    workout_list.add_argument("--page-size", type=int, default=100)
    workout_list.add_argument("--max-pages", type=int, default=10)
    workout_show = workout_subparsers.add_parser("show", help="Show one exact workout template")
    workout_show.add_argument("workout_id")
    workout_update = workout_subparsers.add_parser("update", help="Update one shared workout template")
    workout_update.add_argument("workout_id")
    workout_update.add_argument("json_file")
    workout_update.add_argument("--yes", action="store_true")
    workout_duplicate = workout_subparsers.add_parser("duplicate", help="Duplicate one workout template")
    workout_duplicate.add_argument("workout_id")
    workout_duplicate.add_argument("--name", required=True)
    workout_duplicate.add_argument("--yes", action="store_true")
    workout_delete = workout_subparsers.add_parser("delete", help="Delete one unreferenced workout template")
    workout_delete.add_argument("workout_id")
    workout_delete.add_argument("--yes", action="store_true")
    workout_schedule = workout_subparsers.add_parser("schedule", help="Schedule one workout template")
    workout_schedule.add_argument("workout_id")
    workout_schedule.add_argument("--date", dest="schedule_date", required=True, type=_iso_date)
    workout_schedule.add_argument("--yes", action="store_true")

    calendar = garmin_subparsers.add_parser("calendar", help="Manage planned workout calendar occurrences")
    calendar_subparsers = calendar.add_subparsers(dest="calendar_command")
    calendar_list_parser = calendar_subparsers.add_parser("list", help="List calendar occurrences in a date range")
    calendar_list_parser.add_argument("--from", dest="from_date", required=True, type=_iso_date)
    calendar_list_parser.add_argument("--to", dest="to_date", required=True, type=_iso_date)
    calendar_schedule = calendar_subparsers.add_parser("schedule", help="Schedule a template on a date")
    calendar_schedule.add_argument("workout_id")
    calendar_schedule.add_argument("--date", dest="schedule_date", required=True, type=_iso_date)
    calendar_schedule.add_argument("--yes", action="store_true")
    calendar_move = calendar_subparsers.add_parser("move", help="Move one exact occurrence")
    calendar_move.add_argument("schedule_id")
    calendar_move.add_argument("--date", dest="schedule_date", required=True, type=_iso_date)
    calendar_move.add_argument("--yes", action="store_true")
    calendar_remove = calendar_subparsers.add_parser("remove", help="Remove one exact occurrence")
    calendar_remove.add_argument("schedule_id")
    calendar_remove.add_argument("--yes", action="store_true")
    calendar_replace = calendar_subparsers.add_parser("replace", help="Replace one occurrence with a date-specific variant")
    calendar_replace.add_argument("schedule_id")
    calendar_replace.add_argument("json_file")
    calendar_replace.add_argument("--yes", action="store_true")

    weightxreps = subparsers.add_parser("weightxreps", help="Weight x Reps commands")
    weightxreps_subparsers = weightxreps.add_subparsers(dest="weightxreps_command")

    weightxreps_subparsers.add_parser("auth", help="Authenticate Weight x Reps")

    weightxreps_preview = weightxreps_subparsers.add_parser("preview", help="Preview Weight x Reps rows")
    weightxreps_preview.add_argument("date")

    weightxreps_push = weightxreps_subparsers.add_parser("push", help="Push Weight x Reps rows")
    weightxreps_push.add_argument("date")
    weightxreps_push.add_argument("--yes", action="store_true", help="Replace existing Weight x Reps content")
    weightxreps_push.add_argument("--user-id", type=int, help="Weight x Reps user id for full exercise catalog lookup")

    weightxreps_exercises = weightxreps_subparsers.add_parser(
        "exercises",
        help="Manage Weight x Reps exercise mappings",
    )
    weightxreps_exercise_subparsers = weightxreps_exercises.add_subparsers(
        dest="weightxreps_exercise_command",
    )

    weightxreps_map = weightxreps_exercise_subparsers.add_parser(
        "map",
        help="Map an incoming exercise to an existing Weight x Reps exercise",
    )
    weightxreps_map.add_argument("--incoming", required=True)
    weightxreps_map.add_argument("--existing-name", required=True)
    weightxreps_map.add_argument("--existing-id", required=True, type=int)

    weightxreps_create = weightxreps_exercise_subparsers.add_parser(
        "create",
        help="Allow creating a new Weight x Reps exercise",
    )
    weightxreps_create.add_argument("--incoming", required=True)

    weightxreps_resolve = weightxreps_exercise_subparsers.add_parser(
        "resolve",
        help="Resolve exercise mappings for a vault date",
    )
    weightxreps_resolve.add_argument("date")

    intervals = subparsers.add_parser("intervals", help="Intervals.icu activity commands")
    intervals_subparsers = intervals.add_subparsers(dest="intervals_command")
    intervals_list = intervals_subparsers.add_parser("list", help="List a bounded, read-only activity inventory")
    intervals_list.add_argument("oldest", type=_iso_date)
    intervals_list.add_argument("newest", type=_iso_date)
    intervals_show = intervals_subparsers.add_parser("show", help="Read one exact activity")
    intervals_show.add_argument("activity_id")
    intervals_upload = intervals_subparsers.add_parser("upload", help="Preview or upload one source artifact")
    intervals_upload.add_argument("artifact")
    intervals_upload.add_argument("--external-id", required=True)
    intervals_upload.add_argument("--yes", action="store_true", help="Authorize exactly this upload")
    intervals_update = intervals_subparsers.add_parser("update", help="Preview or update supported fields")
    intervals_update.add_argument("activity_id")
    intervals_update.add_argument("--name", required=True)
    intervals_update.add_argument("--yes", action="store_true")
    intervals_delete = intervals_subparsers.add_parser("delete", help="Preview or delete an exact activity")
    intervals_delete.add_argument("activity_id")
    intervals_delete.add_argument("--yes", action="store_true")

    reconcile = subparsers.add_parser("reconcile", help="Preview a scoped activity lifecycle plan")
    reconcile.add_argument("--target", action="append", choices=("vault", "weightxreps", "intervals"))
    reconcile.add_argument("--all", action="store_true", help="Select every configured compatible target explicitly")


def _dispatch(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    if getattr(args, "command", None) == "sync":
        sync_day_cli(args.date, yes=args.yes)
        return

    if getattr(args, "command", None) == "intervals":
        intervals_cli(args)
        return

    if getattr(args, "command", None) == "reconcile":
        if args.all == bool(args.target):
            parser.error("select repeatable --target values or --all, but not both")
        print(json.dumps({"scope": "all" if args.all else args.target, "status": "preview", "operations": []}))
        return

    if getattr(args, "command", None) == "garmin" and args.garmin_command == "fetch":
        client = get_client()
        fetch_and_print_activities(client, args.date)
        return

    if getattr(args, "command", None) == "garmin" and args.garmin_command == "weight":
        client = get_client()
        print_weight_tag(client, args.date)
        return

    if getattr(args, "command", None) == "garmin" and args.garmin_command == "exercises":
        garmin_exercises_cli(args.garmin_exercise_command)
        return

    if getattr(args, "command", None) == "garmin" and args.garmin_command == "food-log":
        garmin_nutrition_cli(args)
        return

    if getattr(args, "command", None) == "garmin" and args.garmin_command == "import-strength":
        client = get_client()
        _push_json_argument(client, args.json_file)
        return

    if getattr(args, "command", None) == "garmin" and args.garmin_command in {"workout", "calendar"}:
        planned_workout_cli(args)
        return

    if getattr(args, "command", None) == "weightxreps" and args.weightxreps_command == "preview":
        preview_weightxreps_day(args.date)
        return

    if getattr(args, "command", None) == "weightxreps" and args.weightxreps_command == "auth":
        auth_weightxreps_cli()
        return

    if getattr(args, "command", None) == "weightxreps" and args.weightxreps_command == "push":
        push_weightxreps_day_cli(args.date, yes=args.yes, user_id=args.user_id)
        return

    if (
        getattr(args, "command", None) == "weightxreps"
        and args.weightxreps_command == "exercises"
        and args.weightxreps_exercise_command == "map"
    ):
        add_alias_mapping(
            weightxreps_exercise_mapping_path(),
            incoming_name=args.incoming,
            weightxreps_name=args.existing_name,
            weightxreps_id=args.existing_id,
        )
        print("mapped")
        return

    if (
        getattr(args, "command", None) == "weightxreps"
        and args.weightxreps_command == "exercises"
        and args.weightxreps_exercise_command == "create"
    ):
        add_create_mapping(
            weightxreps_exercise_mapping_path(),
            incoming_name=args.incoming,
        )
        print("created")
        return

    if (
        getattr(args, "command", None) == "weightxreps"
        and args.weightxreps_command == "exercises"
        and args.weightxreps_exercise_command == "resolve"
    ):
        preview_weightxreps_day(args.date)
        return

    parser.print_help()


def garmin_exercises_cli(command: str | None) -> None:
    """Manage the public Garmin exercise catalog without authenticating."""
    service = CatalogService()
    try:
        if command == "status":
            result = service.status()
        elif command == "refresh":
            service.refresh()
            result = service.status()
        else:
            raise ValueError("Garmin exercises command is required")
    except CatalogError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    result["source_urls"] = [EXERCISES_URL, TRANSLATIONS_URL]
    print(json.dumps(result, ensure_ascii=False, indent=2))


def build_intervals_client() -> IntervalsClient:
    key = load_intervals_api_key()
    if not key:
        raise RuntimeError("Intervals API key not found; set INTERVALS_API_KEY or ~/.config/training-sync/intervals-api-key")
    return IntervalsClient("0", key)


def intervals_cli(args: argparse.Namespace) -> None:
    """Provider-local commands are preview-first and never touch other adapters."""
    try:
        client = build_intervals_client()
        if args.intervals_command == "list":
            print(json.dumps([asdict(item) for item in client.list_activities(args.oldest, args.newest)], indent=2))
        elif args.intervals_command == "show":
            print(json.dumps(asdict(client.get_activity(args.activity_id)), indent=2))
        elif args.intervals_command == "upload":
            with open(args.artifact, "rb") as artifact:
                payload = {
                    "external_id": args.external_id,
                    "artifact": (args.artifact, artifact),
                }
                _intervals_mutation(client, "upload", None, payload, yes=args.yes)
        elif args.intervals_command == "update":
            _intervals_mutation(client, "update", args.activity_id, {"name": args.name}, yes=args.yes)
        elif args.intervals_command == "delete":
            activity = client.get_activity(args.activity_id)
            _intervals_mutation(client, "delete", args.activity_id, {"deleted": True, "consequence": client.destructive_consequence(activity)}, yes=args.yes)
        else:
            raise ValueError("Intervals command is required")
    except (IntervalsError, ValueError, RuntimeError) as exc:
        # Client errors intentionally do not include API-key material.
        raise SystemExit(str(exc)) from exc


def _intervals_mutation(client: IntervalsClient, operation: str, remote_id: str | None, payload: dict, *, yes: bool) -> None:
    preview = {"provider": "intervals", "operation": operation, "remote_id": remote_id,
               "payload": {key: value for key, value in payload.items() if key != "artifact"},
               "status": "apply" if yes else "preview"}
    print(json.dumps(preview, default=str))
    if not yes:
        return
    result = getattr(client, operation)(remote_id, payload)
    verified_id = str(result) if operation == "upload" else remote_id
    if not client.verify(verified_id, payload):
        raise SystemExit("Intervals read-back verification failed")
    print(json.dumps({"provider": "intervals", "remote_id": verified_id, "state": "verified"}))


def _iso_date(value: str) -> str:
    try:
        calendar_date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid ISO date: {value}") from exc
    return value


def _iso_time(value: str) -> str:
    try:
        parsed = clock_time.fromisoformat(value)
        if parsed.tzinfo is not None or parsed.microsecond:
            raise ValueError
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid local time: {value}") from exc
    return value


def garmin_nutrition_cli(args: argparse.Namespace) -> None:
    """Resolve and preview foods; write only after explicit --yes."""
    try:
        requests = [parse_food_item(item) for item in args.item]
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    result = log_foods(get_client(), args.date, args.time, requests, apply=args.yes)
    _print_structured(result)
    if result.state in {"conflict", "uncertain", "verification_failed", "failed"}:
        raise SystemExit(2)


def _program_name() -> str:
    return os.path.basename(sys.argv[0]) or "training-sync"


def planned_workout_cli(args: argparse.Namespace) -> None:
    """Dispatch planned workout commands with preview-first semantics."""
    try:
        if args.garmin_command == "workout":
            _planned_template_cli(args)
        else:
            _planned_calendar_cli(args)
    except SystemExit:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc


def _planned_template_cli(args: argparse.Namespace) -> None:
    command = args.workout_command
    if command in {"preview", "create", "update", "replace"}:
        planned = _load_planned_workout_argument(args.json_file)
    if command == "preview":
        print(project_planned_workout(planned).preview)
        return
    if command == "create":
        if not args.yes:
            print(json.dumps({
                "status": "preview",
                "schedule_date": getattr(args, "schedule_date", None),
                "preview": project_planned_workout(planned).preview,
            }, ensure_ascii=False, indent=2))
            return
        result = publish_workout(
            get_client(),
            planned,
            authorized=True,
            **({"schedule_date": args.schedule_date} if args.schedule_date else {}),
        )
        _print_planned_result(result)
        return
    if command == "list":
        _print_structured(
            list_workouts(get_client(), page_size=args.page_size, max_pages=args.max_pages)
        )
        return
    if command == "show":
        _print_structured(read_workout(get_client(), args.workout_id))
        return
    if command == "update":
        _print_planned_result(
            update_workout(
                get_client(), args.workout_id, planned, authorized=args.yes
            )
        )
        return
    if command == "duplicate":
        _print_planned_result(
            duplicate_workout(
                get_client(), args.workout_id, name=args.name, authorized=args.yes
            )
        )
        return
    if command == "delete":
        _print_planned_result(
            delete_workout(get_client(), args.workout_id, authorized=args.yes)
        )
        return
    if command == "schedule":
        _print_planned_result(
            schedule_calendar_workout(
                get_client(),
                args.workout_id,
                args.schedule_date,
                authorized=args.yes,
            )
        )
        return
    raise ValueError("Garmin workout command is required")


def _planned_calendar_cli(args: argparse.Namespace) -> None:
    command = args.calendar_command
    client = get_client()
    if command == "list":
        _print_structured(list_calendar(client, args.from_date, args.to_date))
        return
    if command == "schedule":
        _print_planned_result(
            schedule_calendar_workout(
                client,
                args.workout_id,
                args.schedule_date,
                authorized=args.yes,
            )
        )
        return
    if command == "move":
        _print_planned_result(
            move_calendar_workout(
                client,
                args.schedule_id,
                args.schedule_date,
                authorized=args.yes,
            )
        )
        return
    if command == "remove":
        _print_planned_result(
            remove_calendar_workout(client, args.schedule_id, authorized=args.yes)
        )
        return
    if command == "replace":
        planned = _load_planned_workout_argument(args.json_file)
        _print_planned_result(
            replace_calendar_workout(
                client,
                args.schedule_id,
                planned,
                authorized=args.yes,
            )
        )
        return
    raise ValueError("Garmin calendar command is required")


def _load_planned_workout_argument(json_arg: str):
    if json_arg == "-":
        raw = sys.stdin.read()
    else:
        raw = Path(json_arg).read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid planned workout JSON: {exc}") from exc
    return planned_workout_from_dict(data)


def _print_structured(value: object) -> None:
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        value = to_dict()
    else:
        try:
            value = asdict(value)
        except TypeError:
            pass
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def _print_planned_result(value: object) -> None:
    """Print a lifecycle result and use a nonzero exit for non-success states."""
    _print_structured(value)
    state = getattr(value, "state", None)
    if state in {"partial", "uncertain", "verification_failed", "failed", "conflict"}:
        raise SystemExit(2)


def _push_json_argument(client, json_arg: str) -> None:
    try:
        if os.path.isfile(json_arg):
            with open(json_arg, "r", encoding="utf-8") as handle:
                workout_data = parse_workout(handle.read())
        else:
            workout_data = parse_workout(json_arg)
    except ValueError as exc:
        sys.exit(f"Data error: {exc}")

    push_workout(client, workout_data)


def _configured_vault_root() -> Path:
    try:
        return vault_root()
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc


def preview_weightxreps_day(date: str) -> None:
    configured_vault_root = _configured_vault_root()
    token_path = weightxreps_token_path()
    tokens = load_tokens(token_path)
    if tokens is None:
        sys.exit("Weight x Reps token not found. Run training-sync weightxreps auth first.")

    client = build_weightxreps_client(tokens, token_path)
    try:
        rows = preview_weightxreps_day_from_vault(
            configured_vault_root,
            date,
            exercise_ids=client.exercise_ids(date),
            exercise_mappings=load_exercise_mappings(weightxreps_exercise_mapping_path()),
        )
    except ExerciseResolutionRequired as exc:
        _exit_with_resolution_payload(exc)
    print(json.dumps(rows, ensure_ascii=False, indent=2))


def sync_day_cli(date: str, yes: bool) -> None:
    configured_vault_root = _configured_vault_root()
    token_path = weightxreps_token_path()
    tokens = load_tokens(token_path)
    if tokens is None:
        sys.exit("Weight x Reps token not found. Run training-sync weightxreps auth first.")

    try:
        user_id = load_weightxreps_user_id()
    except ValueError as exc:
        sys.exit(str(exc))

    deps = SyncDependencies(
        garmin=get_client(),
        weightxreps=build_weightxreps_client(tokens, token_path),
        vault_root=configured_vault_root,
        mappings=load_exercise_mappings(weightxreps_exercise_mapping_path()),
        user_id=user_id,
    )
    try:
        result = sync_day(date, yes=yes, deps=deps)
    except ExerciseResolutionRequired as exc:
        _exit_with_resolution_payload(exc)
    output = asdict(result)
    output["weightxreps_url"] = _weightxreps_url(deps.weightxreps, date)
    print(json.dumps(output, default=str))


def push_weightxreps_day_cli(date: str, yes: bool, user_id: int | None = None) -> None:
    configured_vault_root = _configured_vault_root()
    token_path = weightxreps_token_path()
    tokens = load_tokens(token_path)
    if tokens is None:
        sys.exit("Weight x Reps token not found. Run training-sync weightxreps auth first.")

    if user_id is None:
        try:
            user_id = load_weightxreps_user_id()
        except ValueError as exc:
            sys.exit(str(exc))

    client = build_weightxreps_client(tokens, token_path)
    try:
        result = push_weightxreps_day(
            configured_vault_root,
            date,
            client,
            exercise_ids={},
            yes=yes,
            exercise_mappings=load_exercise_mappings(weightxreps_exercise_mapping_path()),
            user_id=user_id,
        )
    except ExerciseResolutionRequired as exc:
        _exit_with_resolution_payload(exc)
    print(json.dumps({
        "status": result,
        "weightxreps_url": _weightxreps_url(client, date),
    }))


def _weightxreps_url(client, date: str) -> str | None:
    journal_url = getattr(client, "journal_url", None)
    return journal_url(date) if callable(journal_url) else None


def _exit_with_resolution_payload(exc: ExerciseResolutionRequired) -> None:
    print(json.dumps(exc.payload(), ensure_ascii=False, indent=2))
    raise SystemExit(2) from exc


def build_weightxreps_client(tokens: TokenSet, token_path: Path) -> WeightxRepsClient:
    current_tokens = tokens

    def refresh_token() -> str:
        nonlocal current_tokens
        if not current_tokens.refresh_token:
            raise RuntimeError("Weight x Reps refresh token not found. Run training-sync weightxreps auth first.")

        current_tokens = refresh_access_token(
            client_id=WEIGHTXREPS_CLIENT_ID,
            refresh_token=current_tokens.refresh_token,
        )
        save_tokens(token_path, current_tokens)
        return current_tokens.access_token

    return WeightxRepsClient(tokens.access_token, token_refresher=refresh_token)


def auth_weightxreps_cli() -> None:
    pkce = generate_pkce_pair()
    state = secrets.token_urlsafe(24)
    auth_url = build_authorization_url(
        client_id=WEIGHTXREPS_CLIENT_ID,
        redirect_uri=WEIGHTXREPS_REDIRECT_URI,
        scope=WEIGHTXREPS_SCOPE,
        state=state,
        code_challenge=pkce.code_challenge,
    )
    code = _wait_for_weightxreps_callback(
        WEIGHTXREPS_REDIRECT_URI, expected_state=state, authorization_url=auth_url
    )
    tokens = exchange_code_for_tokens(
        client_id=WEIGHTXREPS_CLIENT_ID,
        redirect_uri=WEIGHTXREPS_REDIRECT_URI,
        code=code,
        code_verifier=pkce.code_verifier,
    )
    save_tokens(weightxreps_token_path(), tokens)
    print(f"Weight x Reps token saved to {weightxreps_token_path()}")


def _wait_for_weightxreps_callback(
    redirect_uri: str, expected_state: str, *, authorization_url: str | None = None
) -> str:
    parsed = urlparse(redirect_uri)
    result: dict[str, str] = {}
    navigation_deadline: float | None = None

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_OPTIONS(self) -> None:
            if (
                urlparse(self.path).path != parsed.path
                or self.headers.get("Origin") != WEIGHTXREPS_WEB_ORIGIN
                or self.headers.get("Access-Control-Request-Method") != "GET"
            ):
                self.send_error(403)
                return
            self.send_response(204)
            self.send_header("Access-Control-Allow-Methods", "GET")
            if self.headers.get("Access-Control-Request-Private-Network") == "true":
                self.send_header("Access-Control-Allow-Private-Network", "true")
            self.end_headers()

        def do_GET(self) -> None:
            nonlocal navigation_deadline
            target = urlparse(self.path)
            if target.path != parsed.path:
                self.send_error(404)
                return
            query = parse_qs(target.query)
            if query.get("state") != [expected_state]:
                self.send_error(400, "Invalid OAuth state")
                return
            if error := query.get("error", [""])[0]:
                if "code" not in result:
                    result["error"] = error
                self.send_error(400, error)
                return
            codes = query.get("code", [])
            if len(codes) != 1:
                self.send_error(400, "Missing or invalid OAuth code")
                return
            if result.setdefault("code", codes[0]) != codes[0]:
                self.send_error(400, "Unexpected OAuth code")
                return
            if (
                self.headers.get("Origin") == WEIGHTXREPS_WEB_ORIGIN
                and self.headers.get("Sec-Fetch-Mode") != "navigate"
            ):
                # The provider navigates to the same URL after its fetch completes.
                if navigation_deadline is None:
                    navigation_deadline = monotonic() + WEIGHTXREPS_CALLBACK_NAVIGATION_TIMEOUT
            else:
                navigation_deadline = monotonic()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Weight x Reps authorization complete. You can close this tab.")

        def end_headers(self) -> None:
            # Weight x Reps follows the redirect with fetch before navigating.
            if self.headers.get("Origin") == WEIGHTXREPS_WEB_ORIGIN:
                self.send_header("Access-Control-Allow-Origin", WEIGHTXREPS_WEB_ORIGIN)
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def log_message(self, format: str, *args) -> None:
            return

    with HTTPServer((parsed.hostname or "127.0.0.1", parsed.port or 80), CallbackHandler) as server:
        if authorization_url is not None:
            print(f"Opening Weight x Reps authorization URL: {authorization_url}")
            print("Your browser may ask Weight x Reps for permission to reach the local callback.")
            webbrowser.open(authorization_url)
        print("Waiting for Weight x Reps authorization callback...")
        deadline = monotonic() + WEIGHTXREPS_AUTH_TIMEOUT
        while "error" not in result:
            remaining = min(deadline, navigation_deadline or deadline) - monotonic()
            if remaining <= 0:
                break
            server.timeout = remaining
            server.handle_request()

    if result.get("error"):
        raise RuntimeError(result["error"])
    if not result.get("code"):
        raise RuntimeError("Timed out waiting for Weight x Reps authorization. Run auth again.")
    return result["code"]
