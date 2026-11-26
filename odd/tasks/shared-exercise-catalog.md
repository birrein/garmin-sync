# Shared exercise catalog
Status: in progress | Branch: feature/exercises-shared-catalog | Base: b8bce6f
Delivery: ask-on-risk; forecast ~900–1500 authored changed lines, separate work-unit commits. Publication not requested. Source proposal stays untracked as previously requested.

## Specs
- S1: “Definir una identidad estable por ejercicio, nombres y alias por proveedor, identificadores cuando correspondan y procedencia o estado de verificación suficiente para evaluar cada equivalencia.” Approved location and format: `src/training_sync/data/exercise_catalog.toml`; model `src/training_sync/domain/exercise_catalog.py`; private Weight x Reps TOML stays local.
- S2: “Distinguir nombres equivalentes de **sustitutos aproximados**. Un ejercicio genérico de una plataforma no demuestra por sí solo que su ejecución sea unilateral; conservar condiciones de ejecución e instrucciones necesarias. No convertir una aproximación en coincidencia exacta ni resolver ambigüedades silenciosamente.”
- S3: “Integrar el catálogo con los consumidores pertinentes de Garmin y Weight x Reps y orientar las skills a consultarlo. Delimitar qué información personal o identificadores locales permanecen en configuración local; no moverlos al repositorio sin comprobar que corresponda.”
- S4: “Mantener la precedencia existente para elecciones explícitas, compatibilidad de la CLI y el comportamiento actual de resolución. Los nombres desconocidos o ambiguos deben seguir siendo visibles y no convertirse silenciosamente en otro ejercicio.”
- S5: “El perfil conserva objetivos, progresión, técnica y decisiones personales; actualizar referencias a equivalencias cuando la nueva fuente esté disponible. Evitar duplicar listas normativas entre perfil, skills y código.”
- S6: “Migrar únicamente equivalencias existentes con evidencia suficiente; revisar conflictos antes de consolidar y conservar las condiciones especiales. No reescribir el historial de entrenamientos ni hacer una migración masiva de ejercicios históricos.”
- S7: “Fitbod: `Single Arm Overhead Cable Tricep Extension`, mostrado en español como `Extensión de Tríceps a Una Mano por Encima de la Cabeza en Polea`; el usuario confirmó que es el ejercicio correcto.” “Garmin: `Cable Overhead Triceps Extension`, entrada genérica utilizada para representar el ejercicio unilateral, acompañada de instrucciones explícitas por brazo.” “Una serie comprende ambos brazos; carga y repeticiones son por brazo y el descanso sigue a ambos lados. Mantener en el perfil la pauta de progresión existente.”
- S8: “Verificar el nombre y vínculo de Weight x Reps en sus fuentes antes de registrarlo; no inventar un ID ni asumir que un ejercicio similar es el mismo.”
- S9: “Verificar la compatibilidad con pruebas relevantes y con casos de resolución exacta, alias, colisiones, sustituciones aproximadas, nombres desconocidos y precedencia explícita. Comprobar en particular la resolución de Katana y que se preserven sus instrucciones por lado.”

## Tasks
- [x] T1 S2,S4,S6,S9 — inventory and characterize existing contracts, baseline tests; parent; commit: same unit as T2
- [x] T2 S1,S2,S7,S9 — shared model and packaged TOML loader; worker + independent verifier; commit: this work unit
- [ ] T3 S2–S4,S6–S7,S9 — integrate Garmin and migrate verified legacy mappings, preserve planned and completed flows; route pending; commit: pending
- [ ] T4 S1–S4,S6,S8–S9 — integrate WxR, preserve local overrides and remote resolution safeguards; route pending; commit: pending
- [ ] T5 S3,S5–S6 — update skills, documentation and migration inventory; route pending; commit: pending
- [ ] T6 S5,S8–S9 — external verification and profile, package smoke and full tests; parent; commit: pending

## Log
- L1: lee el archivo @docs/catalogo-compartido-equivalencias-ejercicios.md dime qué implica y el impacto que tendría en el proyecto para implementarlo (con odd)
- L2: tengo dudas con el catálogo compartido, dónde y en qué formato quedaría?
- L3: ok, apruebo, implementémoslo
- L4: Approved TOML design and incremental implementation; branch created from existing feature/training-skills. No changes to history, local identifiers or remote services without appropriate verification and authorization. Proposal file explicitly excluded from commits.
- L5: Exploration evidence (read-only): existing neutral model lacks provider alias indexing and returns first reverse binding; legacy Garmin import and planned publication differ in unknown handling; WxR CLI uses existing mapping, validates remote IDs and local precedence; WxR serializer only preserves WxR data. Skills include both exact mappings and conditional substitutes. Review risk item 3 for shared resolution contracts; item 1 for any local persistent edits, item 5 for distribution changes.
- L6: Existing `FITBOD_CUSTOM_MAP` has 22 legacy aliases; planned precedence explicit Garmin name > custom > normalized exact Garmin lookup; completed import custom > exact uppercase Garmin lookup > UNKNOWN + warning. WxR local alias before remote names, validation against remote catalog; similarity only suggestions; local write operations retain backup/perms. Skill confirmed mappings include Skullcrusher, Rear Delt Raise, Hip Thrust, Tuck Dragon Flag; the latter is Garmin-only substitution with required activity description. Weaker defaults retain their status, not automatically confirmed. `.venv/bin/python -m pytest -q`: 489 passed (3.46s).
