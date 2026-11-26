# Garmin Exercise Mapping

Use this file before searching the Garmin exercise picker. For the `Dumbbell Rear Delt Raise` and `Pull Up` entries below, the right-hand name is the exact exercise name to put in the `import-strength` JSON; Garmin Connect may display a different human-readable label for the mapped exercise.

## Confirmed mappings

- `Skullcrusher` -> `Lying EZ-Bar Triceps Extension`
- `Dumbbell Rear Delt Raise` -> `Bent Over Lateral Raise`
- `Barbell Hip Thrust` -> `Barbell Hip Thrust with Bench`
- `Tuck Dragon Flag` -> `Reverse Crunch on a Bench`

For `Tuck Dragon Flag`, also set this exact Garmin activity description:

```text
Equivalencia en Garmin: "Reverse Crunch on a Bench" reemplaza a "Tuck Dragon Flag", que fue el ejercicio realmente realizado.
```

After saving, read the same activity back and verify the description. Keep
`Tuck Dragon Flag` as the real exercise name in the daily note and Weight x
Reps; the alias applies only to Garmin.

These mappings were explicitly confirmed by the user and should be preferred unless the user says otherwise.

## Common defaults already used in this workspace

- `Back Squat` -> `Barbell Back Squat`
- `Standing Barbell Calf Raise` -> `Standing Barbell Calf Raise`
- `Hanging Leg Raise` -> `Hanging Leg Raise`
- `Hanging Knee Raise` -> `Hanging Knee Raise`
- `Pull Up` -> `Pull Up`
- `Dip` -> `Body-weight Dip`
- `Barbell Bench Press` -> `Barbell Bench Press`
- `Barbell Incline Bench Press` -> `Incline Barbell Bench Press`
- `Bent Over Barbell Row` -> `Barbell Row`
- `Incline Dumbbell Curl` -> `Incline Dumbbell Biceps Curl`
- `Dumbbell Fly` -> `Dumbbell Fly`
- `Dumbbell Bicep Curl` -> `Dumbbell Biceps Curl`
- `Dumbbell Bulgarian Split Squat` -> `Dumbbell Bulgarian Split Squat`

These are reasonable defaults for this workflow, but they are weaker than the confirmed mappings above.

## Selection rules

1. Prefer exact or near-exact equipment match.
2. Prefer the same movement pattern over a generic muscle-group match.
3. Prefer the Garmin name already used in prior daily notes when it is clearly the same exercise.
4. If Garmin offers multiple plausible options and none is clearly best, ask about that one exercise before saving.

## Output naming

- Garmin entry: use the Garmin exercise name selected in Connect.
- `Weight x Reps` block: use the same Garmin-normalized name by default.
- Daily note prose: use the workout title plus the `Weight x Reps` block; do not maintain a second competing naming scheme unless the user asks for it.
