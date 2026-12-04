# Garmin Exercise Mapping

Use `src/training_sync/data/exercise_catalog.toml` as the source for exercise identities, provider names, evidence and routing policies. The Garmin provider dictionary at `src/training_sync/garmin/garmin_exercises.json` contains native names and enums; intentional legacy overrides in the shared catalog take precedence over conflicting generic entries (notably standard pull-ups).

## Selecting a mapping

1. Find the original exercise by its identity, aliases or exact source-provider names. If several identities match, ask about that exercise.
2. Consult its Garmin binding, equivalence, verification and mapping policy. Existing legacy routes and explicitly authorized directional approximations are distinct from new verified exact routes. An `unverified` entry is a workflow suggestion, not an automatic route.
3. For `legacy_override`, pass the original exact Fitbod/source alias in the import payload, not a Garmin enum or generic picker label (e.g. `Pull Up`, not `PULL_UP`). For a recorded workflow-only substitution, use the Garmin binding's import-safe name; preserve the real exercise in the note and Weight x Reps. Never infer a Weight x Reps name or ID from a Garmin substitute.
4. Otherwise prefer an exact equipment and movement match. Use prior notes only as evidence, not as a replacement for the shared catalog. Ask if multiple plausible choices remain.

## Operational conditions for completed imports

Completed-import set payloads cannot represent per-set execution instructions. For `katana_triceps_extension`, keep the actual unilateral identity and add this activity description:

```text
Katana unilateral: one arm at a time; repetitions and load are per arm; complete both arms before resting.
```

For `tuck_dragon_flag`, set this exact activity description:

```text
Equivalencia en Garmin: "Reverse Crunch on a Bench" reemplaza a "Tuck Dragon Flag", que fue el ejercicio realmente realizado.
```

After saving, read back the same activity and verify the exact required description(s), preserving unrelated description text. Keep the real exercise names in the daily note and Weight x Reps. A generic Garmin entry alone is not evidence of unilateral execution.

## Output naming

- Garmin: use the selected native Garmin name or the original name when a catalog route handles it.
- Weight x Reps and the daily note: retain the actual exercise name when the Garmin mapping is approximate. For exact mappings use the established naming convention and verified Weight x Reps resolution.
- Do not maintain a second competing equivalence table in notes or skills.
