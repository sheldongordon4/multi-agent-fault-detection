# Knowledge Base Index — MAFD

The Coordinator's `kb_retrieve` tool answers from a small SOP knowledge base. This
file documents what's in it and how it's built. Authoritative system design:
`docs/System_Architecture.md`.

## SOP library (`data/sop/`)

Each SOP is a `.md` file with a plain `KEY: value` header (parsed until the first
blank line) followed by the body. Required header keys are **`ID`** and **`TITLE`**;
`SECTION` and `URL` are optional. Files missing `ID`/`TITLE` or with an empty body
are skipped (see `app/rag/kb_loader.py`).

The corpus has 12 SOPs in three groups. All were written for MAFD from standard protection practice; they are
reference documents, not approved utility procedures (the eight newer files say so in their header text).

| File | ID | Title | Group | Signature thresholds |
| ---- | -- | ----- | ----- | -------------------- |
| `SOP-OVLD-001_feeder_overload_thermal_protection.md` | `SOP-OVLD-001` | Feeder Overload and Thermal Protection | Operational | Yes |
| `SOP-MISC-002_feeder_relay_miscoordination.md` | `SOP-MISC-002` | Feeder Relay Miscoordination Investigation | Operational | Yes |
| `SOP-THFT-003_suspected_theft_related_overload.md` | `SOP-THFT-003` | Suspected Theft-Related Overload on Distribution Feeders | Operational | Yes |
| `SOP-TRF-004_transformer_overcurrent_protection.md` | `SOP-TRF-004` | Transformer Overcurrent and Thermal Protection | Operational | Yes |
| `SOP-SLG-005_single_line_to_ground_fault.md` | `SOP-SLG-005` | Single Line-to-Ground Fault Response | Fault type | Qualitative |
| `SOP-LL-006_phase_to_phase_fault.md` | `SOP-LL-006` | Phase-to-Phase Fault Response | Fault type | Qualitative |
| `SOP-LLG-007_double_line_to_ground_fault.md` | `SOP-LLG-007` | Double Line-to-Ground Fault Response | Fault type | Qualitative |
| `SOP-3PH-008_three_phase_fault.md` | `SOP-3PH-008` | Balanced Three-Phase Fault Response | Fault type | Qualitative |
| `SOP-OPEN-009_open_conductor.md` | `SOP-OPEN-009` | Open Conductor and Single-Phasing Response | Fault type | Qualitative |
| `SOP-HIZ-010_high_impedance_fault.md` | `SOP-HIZ-010` | High-Impedance Fault Investigation | Fault type | Qualitative |
| `SOP-FLISR-011_fault_location_isolation_restoration.md` | `SOP-FLISR-011` | Fault Location, Isolation and Service Restoration | Restoration | No |
| `SOP-REC-012_recloser_operation_and_lockout.md` | `SOP-REC-012` | Recloser Operation and Lockout | Restoration | No |

"Signature thresholds" marks the SOPs with a `Fault Signature Identification` section listing I0/I1, I2/I1,
minVa and maxIa thresholds. The fault-type SOPs describe their signature in words under `Conditions`.

## Header format (example)

```
ID: SOP-OVLD-001
TITLE: Feeder Overload and Thermal Protection
SECTION: 3.1 Overload Trip Criteria
URL: https://internal.example/sops/feeder_overload_thermal_protection

This SOP describes how to identify and respond to overload conditions ...
```

The header keys map onto the citation metadata the Coordinator returns
(`source_id` ← `ID`, `title` ← `TITLE`, `section` ← `SECTION`, `url` ← `URL`).

## Vector store

- **Embeddings:** local `BAAI/bge-small-en-v1.5` (384-dim), CPU, offline — no API
  key, no per-call cost (`app/rag/config.py`, `app/rag/vector_store.py`).
- **Store:** Chroma, persisted to `artifacts/kb/` (collection `mafd_sop_kb`).
- **Build/refresh:** `scripts/refresh_kb.py`, or `get_vectordb(force_rebuild=True)`.
  The Docker entrypoint builds it once at container start; the running app then
  **loads** the persisted store rather than rebuilding it.
- **Changing the embedding model changes the vector dimensionality → the store must
  be rebuilt** (`force_rebuild=True`).

## Retrieval

`kb_retrieve(query, k=3)` runs a similarity search and returns a list of
`{source_id, title, section, url, snippet}`. It **degrades gracefully**: if the
store is unavailable it logs and returns `[]`, so a KB hiccup never crashes a
diagnosis — the ticket is produced without citations.
