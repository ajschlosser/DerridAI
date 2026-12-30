<!--
This file is part of DerridAI, a cELF-compliant research workspace
Copyright © 2026  Aaron John Schlosser, PhD

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as
published by the Free Software Foundation, either version 3 of the
License, or (at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
-->

# Backend application architecture

`api/app/` is the implementation root for DerridAI's FastAPI process. It contains transport adapters, domain services, corpus orchestration, scholarly state handling, provider integration, pipeline execution, persistence, and derived search projections.

Use [`api/README.md`](../README.md) for backend setup and validation, [the project architecture](../../docs/ARCHITECTURE.md) for the cross-process view, [`docs/CODE_READABILITY.md`](../../docs/CODE_READABILITY.md) for naming/docstring/refactor conventions, and [`AGENTS.md`](../../AGENTS.md) for repository-wide invariants.

## Ownership and dependency direction

The backend deliberately separates transport from domain behavior and canonical state from derived projections.

- `main.py` is the minimal ASGI entrypoint.
- `application.py` constructs FastAPI, middleware, exception handling, and router composition.
- `routers/` owns REST transport. Route handlers should delegate rather than become the domain implementation.
- `celf_queries/` owns transport-independent scholarly reads shared by REST and GraphQL.
- `graphql/` is a read-only query façade. Mutations remain REST commands.
- `realtime/` is the WebSocket notification plane. It reports that state changed; it is never canonical state.
- `pipelines/` owns versioned computational pipeline definitions, validation, wiring, execution, tracing, benchmarking, and comparison.
- The `corpus/`, `source/`, `metadata/`, `research/`, and `jobs/` subpackages own domain behavior, alongside focused provider and LLM modules at the app root.
- `persistence.py`, `system_store.py`, and related stores hold server-owned durable state. Chroma modules hold derived/rebuildable projections rather than canonical scholarly authority.

```mermaid
flowchart LR
    Browser[Vue browser client]

    subgraph Transport["FastAPI transport"]
        REST["routers/ · REST commands + reads"]
        GQL["graphql/ · read-only GraphQL"]
        WS["realtime/ · WebSocket notifications"]
    end

    subgraph Domain["Application and domain services"]
        CQ["celf_queries/"]
        Corpus["corpus_* + source_*"]
        Pipelines["pipelines/"]
        Research["rag.py + researcher_view.py"]
        Jobs["job_* + job_state.py"]
        Providers["llm.py + llm_tools.py"]
    end

    subgraph Authority["State and projections"]
        Canonical["Canonical corpus / assertions / provenance"]
        System["System SQLite / persistence"]
        Chroma["Chroma derived projections"]
    end

    Browser --> REST
    Browser --> GQL
    Browser <-->|bounded events| WS

    REST --> Corpus
    REST --> Pipelines
    REST --> Research
    REST --> Jobs
    REST --> CQ
    GQL --> CQ

    Corpus --> Canonical
    Corpus --> System
    Pipelines --> System
    Research --> Canonical
    Jobs --> System
    CQ --> Canonical
    CQ --> Chroma

    Corpus --> Providers
    Pipelines --> Providers
    Research --> Providers

    Corpus -. derived indexing .-> Chroma
    Research -. retrieval .-> Chroma
    DomainEvents["operation_events.py"] --> WS
    Corpus --> DomainEvents
    Pipelines --> DomainEvents
    Jobs --> DomainEvents
```

## Major subpackages

| Path                        | Responsibility                                                         |
| --------------------------- | ---------------------------------------------------------------------- |
| `routers/`                  | REST HTTP adapters grouped by domain                                   |
| `celf_queries/`             | Shared cELF-aware read services                                        |
| `graphql/`                  | Strawberry schema, permissions, loaders, and read resolvers            |
| `realtime/`                 | Authenticated WebSocket protocol, broker, subscriptions, and resources |
| `pipelines/`                | Typed/versioned computational pipeline system                          |
| `metadata_schema_profiles/` | Server-provided metadata profile definitions                           |
| `locales/`                  | Backend localization dictionaries                                      |
| `site_assets/`              | Static publication assets                                              |

The large flat portion of this directory is intentional but should continue to move toward focused modules rather than a new monolith. New behavior belongs with the domain that owns its invariants.

## State and authority rules

Canonical scholarly state includes source identity, Records and revisions, FieldAssertions, review decisions, exact evidence bindings, and validated claims. Derived embeddings, Chroma collections, caches, semantic indexes, retrieval rankings, and realtime payloads must never silently become more authoritative than that state.

LLM output is untrusted until deterministic schema, evidence, provenance, and vocabulary validation accepts it. Citation resolution, IDs, source binding, exact-quote checks, and publication invariants belong to deterministic code.

## Adding backend behavior

Prefer this sequence:

1. Put domain logic in the focused owning module or subpackage.
2. Expose commands through the appropriate REST router.
3. Put reusable reads in `celf_queries/` when both REST and GraphQL need them.
4. Emit bounded change notifications through `operation_events.py`; do not import socket code into domain managers.
5. Persist canonical or operational state through the owning store.
6. Add topical tests under `tests/`.

Do not grow `main.py`, the `jobs/` façade, or `corpus/corpus_builder.py` merely because an existing compatibility import points there.

## Working in large or compatibility modules

Several older orchestration surfaces remain large because their public imports and lifecycle state are still being decomposed. Before adding logic to one of them, search for an existing focused sibling module and trace the call site that owns the invariant. A good extraction keeps the compatibility surface as a delegator and gives the new behavior a topical test.

When an algorithm is necessarily dense—segmentation topology, evidence reconciliation, queue state, revision replay, pipeline wiring—use descriptive intermediate names and comments for the non-obvious invariant or ordering rule. Do not add comments that merely translate the next line into English. Private helpers should have docstrings when a caller cannot infer their safety/failure contract from the signature.

Common traps:

- `corpus/corpus_builder.py` coordinates many `corpus_*` modules; new segmentation, enrichment, review, publication, or schema rules normally belong in those focused modules.
- The `jobs/` package façade is a compatibility export layer; durable behavior belongs in `jobs/job_state.py` or the topical `job_*` modules.
- `site_assets/derridai-sdk.js` and `site_assets/derridai-site.js` are generated frontend artifacts. Change `web/sdk/` or `web/site/` and regenerate them.
- Realtime delivery code must not become a second persistence path. Emit bounded events through `operation_events.py`, then let clients refetch canonical state.
- Chroma is a projection boundary. Code that needs authoritative Record, revision, FieldAssertion, review, or evidence state must read the canonical owner instead.

### Backend readability traps

- Prefer explicit domain names (`record_revision`, `candidate_seam`, `source_document`) over generic `data`, `item`, `obj`, or one-letter names once a value survives more than a few obvious lines.
- Complex orchestration should expose phases with helpers/comments: snapshot, validate/compute, reconcile/commit, then notify/project. The order matters around locks and provenance.
- Keep comments about invariants and authority. Do not delete a "why this is ordered this way" comment merely because the code was reformatted.
- A large module is not automatically wrong, but a new unrelated responsibility belongs in a focused module with regression coverage rather than in the nearest monolith.
