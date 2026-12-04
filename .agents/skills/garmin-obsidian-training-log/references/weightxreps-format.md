# Weight x Reps Format

Use this as the operational reference for the final block.

## Required shape

Put the final log in a fenced `text` block:

```text
2026-04-17
@ Duration: 58:53.0
@ Avg HR: 103
@ Max HR: 145
@ Calories: 246

#Pull-up
BW x 8, 8, 8

#Barbell Row
59kg x 10, 10, 10
```

## Rules

- First line: `YYYY-MM-DD`.
- `@` tags are optional. Include only values you actually know.
- Common useful tags for this workflow:
  - `@ Duration: HH:MM:SS.s`
  - `@ Avg HR: N`
  - `@ Max HR: N`
  - `@ Calories: N`
  - `@ 72 bw` when bodyweight is known and useful
- If any exercise uses `BW`, the bodyweight tag is required.
  Get it from Garmin Connect for that date; when there is no same-day weigh-in, use the closest available Garmin weigh-in by calendar date.
- Exercise headings use `#Exercise Name`.
- Use `BW` for bodyweight work.
- Prefer compact weight notation with no space before `kg`, for example `11kg x 15, 15`.
- Preserve each physical set when reps differ or when RPE/RIR must identify the final set; do not write mixed reps such as `12, 13` on one line.
- Attach RPE/RIR only to the final physical set of each exercise by default. Keep that set on its own line.
- Consolidate only same-weight, same-rep sets that have no per-set RPE/RIR.
- If an exercise uses more than one weight, split it into multiple lines under the same heading.

## Formatting defaults for this workspace

- Prefer Garmin-normalized exercise names in the final block.
- Keep the block directly usable in `weightxreps.net` without additional editing.
- When Garmin metrics are visible after saving, include them in the block.
- If a metric is not visible or not trustworthy, omit it instead of guessing.
- After a successful Weight x Reps write and read-back, return the direct journal URL for the authenticated user and date.

## Workspace source of truth

If needed, compare against:

- `/Users/birrein/Library/CloudStorage/GoogleDrive-birrein@gmail.com/Mi unidad/Obsidian/brn-vault/300 Resources/Formato registro entrenamientos weightxreps.net.md`
- historical daily notes in `daily/2026/04-April/`
