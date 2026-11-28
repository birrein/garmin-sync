---
name: garmin-obsidian-training-log
description: Register completed Garmin activities in Obsidian and Weight x Reps, including importing Fitbod strength screenshots into Garmin before synchronizing the workout.
---

# Garmin Obsidian Training Log

## Overview

This skill standardizes personal training logging across Garmin Connect, the Obsidian vault, and Weight x Reps.

Garmin Connect is the source of truth for completed activity data. Fitbod can supply strength exercise details for import and the user's recorded RIR for a completed workout, including one already recorded in Garmin.

Use this skill only for this personal flow. It assumes Garmin Connect, the local `training-sync` CLI, Chrome, and the Obsidian vault are available in the same local environment.

## Defaults

- Default completed-workout flow: **Garmin → Obsidian daily → Weight x Reps**. A request to register a completed workout with this skill includes saving and verifying Weight x Reps; do not stop at a formatted block or preview, or ask again merely to perform this default step.
- Respect an explicit narrower request (for example, vault only, Garmin only, read-only, or preview only). Advice and planned workouts do not authorize completed-activity synchronization.

- Inputs:
  - Garmin Connect activity already recorded, optional target date or activity type.
  - For strength workouts: Fitbod screenshots or exercise details, including recorded RIR when available; optional target date and intended workout title.
- Garmin mode: script-first.
  For Fitbod strength imports, prefer the `training-sync` CLI resolved from `PATH` over direct Chrome editing. Use Chrome for visual inspection, login recovery, or fallback when the CLI cannot resolve the activity or exercise mapping.
- Daily note format:
  - Running and endurance activities: concise Garmin metrics plus a fenced `text` block.
  - Strength activities: prefer the `Weight x Reps` block as the primary training record.
- Output contracts:
  - Existing Garmin activity: daily note and Weight x Reps updated and verified; final response names Garmin as the source and includes both provider links.
  - Fitbod strength import: Garmin updated and verified, daily note updated, and Weight x Reps saved and verified; final response includes the recorded block and both provider links.
  - Weight x Reps sync: after a successful save and read-back, final response includes the direct journal URL `https://weightxreps.net/journal/<username>/<YYYY-MM-DD>` for the authenticated user.
- If Garmin Connect is unavailable, not logged in, or has no clear matching activity, stop and ask before using another source.
- If the daily note for the target date does not exist, stop and ask before creating anything.
- If a strength exercise does not have a clear Garmin equivalent, stop on that exercise and ask a focused confirmation question before saving Garmin.

## Source Rules

- For completed running, cycling, walking, hiking, and other recorded activities, use Garmin Connect as the original source.
- Do not use TrainingPeaks, Runna, calendar `.ics` feeds, or planned workouts as the source for actual distance, time, pace, heart rate, calories, elevation, cadence, power, or training load.
- TrainingPeaks/Runna/calendar data may be used only for planned workout context, such as the intended title or planned distance, and must be labeled as plan/context rather than actual result.
- If Garmin and a planning source disagree, keep Garmin actuals and optionally mention the planned target separately.
- Never invent metrics. Include only values visible in Garmin or explicitly provided by the user.
- If Garmin shows multiple plausible activities for the target date, ask the user which one to log before editing the daily note.

## Workflow

1. Resolve the task type.
   Identify whether the user wants:
   - a Garmin activity logged to Obsidian,
   - a Fitbod strength workout imported into Garmin and then logged,
   - or both.
   In either completed-workout case, include Weight x Reps synchronization by default unless the user explicitly limits destinations.

2. Resolve the target date.
   If the user gave a date, use it. Otherwise use the current local date unless the screenshots, Garmin activity, or conversation clearly indicate another date.

3. Locate the Garmin activity.
   For strength imports, first verify that the local CLI is available, then use it directly:

   ```bash
   command -v training-sync
   training-sync garmin fetch YYYY-MM-DD
   ```

   Do not assume an absolute checkout or installation path. If the command is unavailable, stop and ask the user to install the CLI or activate its environment. Confirm that the target date has exactly one plausible strength activity before importing. If authentication is expired, recover it before proceeding. If there are multiple plausible strength activities, stop before using `import-strength` and ask the user which activity to target. The CLI selects the first strength activity it finds for the date and has no activity-ID argument; identifying or selecting an activity in Chrome does not make the CLI import target that activity. Continue only through an independently verified operation that explicitly targets the selected activity; otherwise report that the import is blocked.

   For Garmin-only logging, `training-sync garmin fetch YYYY-MM-DD` is also the preferred first read because it prints the Markdown metrics block. Use Chrome when visual fields are missing from the CLI output or when the user specifically asks to inspect the page.

   When only the body-weight tag is needed, use:

   ```bash
   training-sync garmin weight YYYY-MM-DD
   ```

   Capture the exact `activityId` of the selected activity and construct its direct URL:

   ```text
   https://connect.garmin.com/modern/activity/<activityId>
   ```

   If the normal fetch output omits the ID, obtain it from the Garmin API response or the activity page in Chrome. Do not claim a Garmin write or sync is complete without resolving the ID of the activity that was changed.

4. For running or endurance activities, extract Garmin metrics.
   Capture the useful visible fields, commonly:
   - title,
   - distance,
   - duration,
   - average pace or speed,
   - average heart rate,
   - max heart rate,
   - calories,
   - elevation gain,
   - training load,
   - average power,
   - average cadence,
   - route or location if useful.

   When the user asks to consult Fitbod for a completed strength workout or its RIR, open the matching workout and inspect the detail of **each completed exercise**. The workout summary may show sets without effort: in each exercise, find `Rate Your Last Set` / `How many more reps could you do?`, scrolling if needed, and record the selected value as that exercise's last-set RIR. Treat `4+` as a lower bound, not an exact RIR of 4. Do not report RIR as unavailable based on the summary alone; identify any exercise whose detail or selection could not be read. Never infer an unselected value. Preserve the RIR in the daily note and, when an exact RIR is available, use its equivalent RPE (`10 − RIR`) on only the last physical set in Weight x Reps. Do not convert `4+` to an exact RPE.

5. For Fitbod strength imports, update Garmin first.
   Extract the workout from the screenshots.
   Capture exercise names, set counts, reps, load, and whether the exercise is bodyweight.
   Read [references/garmin-exercise-mapping.md](references/garmin-exercise-mapping.md) and the packaged shared catalog `src/training_sync/data/exercise_catalog.toml` before choosing Garmin exercise names. The shared catalog defines provider policy; Garmin's live public native catalog supplies current category/enum identities and labels. Keep local Weight x Reps IDs in local configuration only. Strength preview may access the public endpoints and fetch/cache the catalog on cold or stale cache, without Garmin authentication; non-strength preview remains offline.
   Build a JSON payload with this shape:

   ```json
   {
     "date": "YYYY-MM-DD",
     "title": "Workout title",
     "exercises": [
       {
         "name": "Garmin-normalized exercise name",
         "sets": [
           {"reps": 10, "weight": 20}
         ]
       }
     ]
   }
   ```

   Use the shared catalog and mapping reference for provider names, evidence, and policy. Use `weight: 0` for bodyweight sets. Approximate workflow choices (including Rear Delt Raise and Tuck Dragon Flag) do not authorize automatic program routing; preserve the actual exercise name in the daily note and Weight x Reps.

   Save the payload as a JSON file, then import it with the local CLI:

   ```bash
   training-sync garmin import-strength /path/to/workout.json
   ```

   The script updates the Garmin activity title whenever the payload has `title`, then replaces the exercise-set table with ACTIVE/REST rows derived from the payload.

   After pushing, verify by reading the same activity back from Garmin through the script/API. Confirm the saved title, active set count, exercise names, reps, and weights. Open `https://connect.garmin.com/modern/activity/<activityId>` in Chrome when the user wants to visually inspect the workout or when API verification is insufficient.
   The completed-import payload cannot carry per-set cues. For Katana, add the
   unilateral per-arm execution cue as the Garmin activity description after
   import, then read the same activity back and verify the exact description.
   Apply other required descriptions documented in
   [references/garmin-exercise-mapping.md](references/garmin-exercise-mapping.md),
   then read the same activity back and verify their exact text too. Preserve
   the actual exercise name in the daily note and Weight x Reps; never infer a
   Weight x Reps binding from a Garmin mapping.

6. Build the daily note block.
   For strength, read [references/weightxreps-format.md](references/weightxreps-format.md). Use Garmin-normalized names for exact mappings if consistent with verified Weight x Reps resolution; for approximate Garmin substitutions, retain the actual exercise name unless the user explicitly chooses otherwise.
   For running, prefer this shape:

   ```text
   2026-06-06

   #Running
   15.75km
   @ Duration: 01:46:39.0
   @ Avg Pace: 06:46.0
   @ Avg HR: 162
   @ Max HR: 184
   @ Training Load: 263
   @ Elev Gain: 471
   @ Avg Power: 299
   @ Avg Cadence: 160
   @ Calories: 1260
   ```

   Omit unknown tags. Keep units compact and consistent with historical daily notes.

7. Update the daily note.
   Locate the daily note using the vault pattern:
   `daily/YYYY/MM-Month/YYYY-MM-DD-Weekday.md`
   Insert the training entry inside `## 🏃 Training`.
   Keep the surrounding note structure intact.
   Prefer this shape:
   - activity or workout name on its own bullet,
   - optional short Garmin metrics line,
   - a fenced `text` block with the exact normalized content.

8. Save and verify Weight x Reps (required by default).
   Use the verified completed record and reported RIR/RPE, excluding any remaining planned workout blocks. Read the existing remote day before replacement and preserve other completed activities and strength entries for that date; do not overwrite unrelated entries with a single-workout payload. For body weight (`@ bw`), Garmin Connect (`training-sync garmin weight YYYY-MM-DD`) is always authoritative and must overwrite any stale or pre-existing body weight in Weight x Reps or the daily note.

   For a reconciled strength day, run:

   ```bash
   training-sync weightxreps preview YYYY-MM-DD
   training-sync weightxreps push YYYY-MM-DD --yes
   ```

   Inspect the preview before executing the push: exercise order, physical set count, loads, repetitions, bodyweight, and RPE only on each exercise's final physical set. For endurance or mixed days, use the CLI's full-day reconciliation workflow (`training-sync sync YYYY-MM-DD --yes`) after checking that it preserves the day's other activities and subjective notes; a strength-only preview does not prove cardio was included.

   Read the saved remote day back and compare those same fields, plus cardio duration/distance when applicable. The CLI's checked read-back may satisfy this requirement; a save receipt or preview alone cannot. Confirm there are no `Unconsolidated reps` comments and resolve the authenticated journal URL.

   If authentication, mapping, conflicting remote data, or verification blocks synchronization, preserve verified Garmin/vault work, report the specific blocker and partial completion, and request only the missing information needed to continue. Do not silently omit Weight x Reps or claim the full flow is complete.

9. Update dedicated progression trackers in the vault (when applicable).
   Whenever a logged strength workout includes exercises tracked in dedicated progression notes, update the corresponding tracker table in the same synchronization turn using the verified Garmin sets, canonical Garmin body weight, and reported final-set RIR:
   - **Pull-up / Lat Pulldown:** Append or update the session row in [/Users/birrein/Library/CloudStorage/GoogleDrive-birrein@gmail.com/Mi unidad/Obsidian/brn-vault/300 Resources/Progresión de dominadas y jalón al pecho.md](/Users/birrein/Library/CloudStorage/GoogleDrive-birrein@gmail.com/Mi%20unidad/Obsidian/brn-vault/300%20Resources/Progresi%C3%B3n%20de%20dominadas%20y%20jal%C3%B3n%20al%20pecho.md) (daily link, Garmin body weight, pull-up reps and final RIR, lat pulldown load/reps per set, final RIR, and next adjustment per the tracker's rule).
   - **Bilbo Bench Press (when an active Bilbo cycle set is performed):** Update [/Users/birrein/Library/CloudStorage/GoogleDrive-birrein@gmail.com/Mi unidad/Obsidian/brn-vault/300 Resources/Método Bilbo - Press banca.md](/Users/birrein/Library/CloudStorage/GoogleDrive-birrein@gmail.com/Mi%20unidad/Obsidian/brn-vault/300%20Resources/M%C3%A9todo%20Bilbo%20-%20Press%20banca.md).

10. Return the final block and provider links.
   The final user-facing block should be the same block inserted into the daily note, or derived from the same normalized structure if the daily note uses surrounding prose.
   Whenever the task created, synchronized, or modified a Garmin activity, also include a clickable direct link using the verified activity ID, for example:

   ```markdown
   [Ver “Workout title” en Garmin Connect](https://connect.garmin.com/modern/activity/123456789)
   ```
   When Weight x Reps was synchronized, resolve the authenticated username and include:

   ```markdown
   [Ver entrenamiento del YYYY-MM-DD en Weight x Reps](https://weightxreps.net/journal/<username>/YYYY-MM-DD)
   ```

## Garmin Activity Link Rule

- A direct Garmin Connect activity link is mandatory in the final response after every successful create, sync, or modification involving Garmin.
- Verify that the URL contains the `activityId` of the same activity that was read back after the write.
- Include the link even when the task also updates Weight x Reps, Obsidian, or another destination.
- If the activity ID cannot be resolved, report that limitation and do not present the Garmin operation as fully completed.

## Running Log Rules

- Garmin Connect is mandatory for actual running metrics unless the user explicitly provides the numbers.
- Use `#Running` inside the fenced block.
- Put the distance as a bare metric line, for example `8.02km`.
- Use average pace as `@ Avg Pace: MM:SS.s` when Garmin exposes pace.
- Include `@ Elev Gain`, `@ Avg Power`, `@ Avg Cadence`, and `@ Training Load` only when visible or confidently extracted from Garmin.
- If the activity was clearly partial, stopped early, or a recovery/failed attempt, reflect that in the prose bullet rather than changing Garmin metrics.
- If only planned workout data is available, do not present it as a completed run. Ask whether to wait for Garmin or log a plan-only note.

## Strength Import Rules

- Use Fitbod exercise details as an input for strength imports and for recorded subjective RIR; retain Garmin as the source for completed activity metrics and recorded sets.
- Use the `training-sync` command resolved from `PATH` as the primary write tool for Garmin strength imports. Do not assume an absolute checkout or installation path. Direct browser editing is fallback, not the default.
- Run `training-sync garmin fetch YYYY-MM-DD` before pushing to ensure there is a clear strength activity for the target date.
- Use `training-sync garmin weight YYYY-MM-DD` instead of ad hoc Python when only the nearest Garmin weigh-in/body-weight tag is needed.
- Prefer a JSON file with `training-sync garmin import-strength FILE`; the CLI also accepts inline JSON as the positional argument. Do not save a payload if any exercise mapping is uncertain.
- Verify the write by reading Garmin back after the push; do not rely only on the success log.
- Confirmed Garmin mappings take precedence over broad similarity.
- If Garmin exposes multiple plausible exercises, choose the closest movement pattern and equipment match.
- Do not silently force uncertain mappings for niche movements.
- When blocked by ambiguity, ask only about that specific exercise, not the whole workout.

## Daily Note Rules

- Use the existing daily note for the resolved date.
- Do not reorganize the note.
- Keep the entry concise and compatible with the user's historical pattern.
- Prefer a fenced `text` block for both running and strength logs.
- For strength, prefer the `Weight x Reps` block over ad hoc bullet summaries when the user is going to paste into `weightxreps.net`.
- If Garmin metrics are visible after saving or reading the activity, include useful tags such as duration, average heart rate, max heart rate, and calories in the block when available.

## Weight x Reps Rules

- Saving and read-back are required for the default completed-workout flow; producing a compatible text block or running preview alone is not synchronization.

- Use a fenced code block with info string `text`.
- Start with `YYYY-MM-DD`.
- Include `@` tags only when you know the value.
- Use `BW` for bodyweight.
- When any exercise line uses `BW`, include a bodyweight tag near the top of the block, for example `@ 71.4 bw`.
- Source bodyweight from Garmin Connect (`training-sync garmin weight YYYY-MM-DD`): exact workout date first, otherwise the closest available weigh-in. Garmin bodyweight is canonical and must replace any stale or pre-existing bodyweight already stored in Weight x Reps for that date; never preserve an older Weight x Reps bodyweight over Garmin's weigh-in.
- Use one heading per exercise with `#Exercise Name`.
- Preserve physical set semantics. Put each physical set on its own line when reps differ or when RPE/RIR must identify the final set.
- Never encode different reps in one line such as `12, 13`; this creates an `Unconsolidated reps` comment and loses the exact set representation in Weight x Reps.
- By default, associate RPE/RIR only with the final physical set of each exercise. If an exercise has an RPE/RIR suffix, earlier sets must not carry one.
- Consolidate same-weight, same-rep sets only when no per-set RPE/RIR is needed; never attach an effort tag to a consolidated multi-set line.
- Keep units compact, for example `59kg x 10, 10, 10`.
- Before pushing, preview the parsed rows and verify exercise order, physical set count, weight, reps, and final-set RPE placement. After pushing, read the day back and verify the same fields, with no `Unconsolidated reps` comments.

## Garmin Mapping Rules

- Consult `src/training_sync/data/exercise_catalog.toml` as the shared source for verified provider equivalences, aliases, conditions, and mapping policy; resolve current Garmin native identities from its dynamic public catalog. Personal IDs remain in local configuration.
- Confirmed mappings take precedence over broad similarity.
- If Garmin exposes multiple plausible exercises, choose the closest movement pattern and equipment match.
- Prefer the Garmin name already used in prior daily notes when it is clearly the same exercise.
- Do not silently force uncertain mappings for niche movements. Approximate or workflow-only catalog suggestions are not automatic program routes unless their policy explicitly authorizes it.
- When blocked by ambiguity, ask only about that specific exercise, not the whole workout.

## References

- Weight x Reps quick rules: [references/weightxreps-format.md](references/weightxreps-format.md)
- Garmin exercise equivalences: [references/garmin-exercise-mapping.md](references/garmin-exercise-mapping.md)
- Workspace-specific source note:
  [/Users/birrein/Library/CloudStorage/GoogleDrive-birrein@gmail.com/Mi unidad/Obsidian/brn-vault/300 Resources/Formato registro entrenamientos weightxreps.net.md](/Users/birrein/Library/CloudStorage/GoogleDrive-birrein@gmail.com/Mi%20unidad/Obsidian/brn-vault/300%20Resources/Formato%20registro%20entrenamientos%20weightxreps.net.md)
