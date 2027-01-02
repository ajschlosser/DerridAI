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

# Conformance reporting

A conformance label is a claim, and a claim must never exceed the evidence
behind it. This document describes how DerridAI reports cELF conformance:
what the evaluator checks, what each report and claim package says, where
those facts surface, and how a full conformance claim becomes available for a
proposed release. The normative requirements live in
[SPECIFICATION.md](../SPECIFICATION.md); this document describes the current
reporting behavior of the implementation.

## The rule every surface follows

DerridAI's conformance evaluator checks **file-level** Record structure,
identity and integrity. It does not observe the review workflow or runtime
behavior, and it does not deploy anything. An artifact that passes every
file-level check therefore earns the words _"file-level conformance verified
for the tested profiles"_ — never a bare, unqualified "conformant".

The core invariant, enforced in
[`api/app/celf_conformance.py`](../api/app/celf_conformance.py): **no
incomplete scope receives a full conformance label.** The report's
`full_conformance` field stays `false` while any tested scope, profile or
extension semantics remain unevaluated. It is the only field that may ever
support an unqualified label.

## The scoped conformance report (reference JSON)

`evaluate_celf_conformance()` produces one report, the explicit reference JSON
for every candidate conformance claim. It carries:

- **Specification and contract versions** — `spec_version`, and
  `contract_versions` (the cELF specification version, the publication
  format version, and the pinned metadata schema identity).
- **Profiles** — the owner-defined profile set (Core, Evidence,
  Claim-Binding, Reproducible Research, Researcher-Controlled Execution,
  Retrieval, CorpusPublication). The file-level evaluator tests Core and
  CorpusPublication; every other profile is reported `not_evaluated` with a
  matching limitation rather than silently dropped.
- **Tested scope** — `tested_scope` states plainly that the check was
  `file_level`, that `behavioral_evidence` was **not** evaluated, and that
  `deployment_evidence` was **not** evaluated. File checks are never
  presented as behavioral or deployment evidence.
- **Per-rule outcome ledger** — every rule the evaluator checks is named
  exactly once with the outcome it reached (`pass`, `fail` or `not_tested`).
  Failed rules become the profile blockers, so the ledger and the blocker
  lists cannot drift apart.
- **Preserved unknown extensions** — a Record field no authoritative contract
  declares is preserved exactly as-is (never reinterpreted, never dropped)
  and reported as an unverified limitation.
- **Limitations** — the plain-language reasons a file-level pass is not a
  full conformance claim.

Two safeguards are worth naming because they protect scholarly provenance:

- A **lost selector** (a current selection whose assertion cannot be
  resolved in the record's own bucket) fails the verdict, checked on the raw
  Record so normalization's silent repair cannot hide it.
- An **empty publication** reports `not_tested` for record-level rules — it
  never earns a vacuous pass.

## The claim package: an explicit reference JSON per candidate claim

A _candidate conformance claim_ is one specification/profile/scope
combination the system could assert. `build_conformance_claim_package()`
turns a scoped report into the machine-readable evidence package for every
candidate claim:

- One entry per profile, plus the full-conformance entry. Each entry states
  its `claim_id` (for example `core:file-level`), its `status`
  (`evidenced`, `non_conformant`, `not_evaluated` or `deferred`), the
  `permitted_statement` a surface may use, the tested scope, the contract
  versions, the per-rule outcomes for that profile, and the limitations.
- The package **embeds the reference report verbatim**, so the mapping from
  package to report is lossless by construction: nothing is dropped, and the
  `lossless_mapping` block documents exactly how each entry is projected from
  the report.
- The full-conformance entry is always `deferred` from the file-level
  evaluator: its scope is never complete, and no `permitted_statement`
  exists for it.

The `permitted_statement` for an evidenced claim always names the tested
scope, so a passing label can never be quoted as an unqualified conformance
claim.

## Signed release disposition: how a full claim becomes available

A full conformance claim stays **deferred** until the proposed release commit
carries a signed evidence package. The mechanism
(`build_release_disposition` / `verify_release_disposition`) records that
process. Signing is **the owner's act**, performed out of band — no DerridAI
code path signs a disposition, and none can emit a full conformance claim.

The procedure:

1. **Build the evidence.** Run the evaluation and build the claim package.
   The package states what was tested, the per-rule outcomes and the
   limitations.
2. **Propose the release commit.** The disposition names the proposed
   release commit as a full lowercase hex Git object id. It may also reference
   the durable publication identity (corpus id, publication id, publication
   version); a partially filled identity is refused.
3. **Sign out of band.** The owner signs the package's canonical bytes with
   the owner's chosen signature form and records the signature in the
   disposition (state, form, value, signer, time). The system never does this
   step.
4. **Verify the binding.** `verify_release_disposition()` checks that the
   disposition is well-formed, names a real commit, binds to the exact
   package provided (canonical-JSON SHA-256 digest match), declares a
   durable publication identity when it carries one, and records a complete
   owner signature. Cryptographic verification of the signature value
   belongs to the declared signature form's tooling and is delegated to it —
   the verifier says so instead of implying more.
5. **The claim becomes available.** Only when the binding is verified, the
   owner's signature is fully recorded, **and** the package's own evidence
   supports a full claim does the disposition report
   `full_conformance_claim_available`. A signature over a package whose
   evidence does not support the claim never opens the gate: a label must not
   exceed its evidence, signed or not.

The verification result is a statement about the disposition's state, never a
claim itself. The full conformance claim remains the owner's act, citing the
verified disposition and the package's limitations.

> **Owner decision (recorded 2027-01-01).** Release dispositions standardize
> on a **GPG detached signature**. The owner signs the package's canonical
> bytes with their GPG key and records the form, the signature value, and the
> signer in the disposition; cryptographic verification is delegated to GPG's
> tooling. The mechanism itself stays form-agnostic — it records whatever
> form a disposition declares — so a future change of standard would be a
> documentation decision, not a code change.

## Where the same facts surface

Every surface reports the same scope facts for the same input, using the
same vocabulary:

| Surface                                        | What it carries                                                                                                                                                                                                                           |
| ---------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Evaluator (`celf_conformance.py`)              | The scoped report (reference JSON) and the claim package builder.                                                                                                                                                                         |
| API publication payload                        | The publication embeds the full scoped report (`celf_conformance`) alongside the `celf_conformant` flag.                                                                                                                                  |
| Publication manifest header                    | The publication manifest sidecar quotes the same scoped report and the labelled digests.                                                                                                                                                  |
| CLI run manifest (`headless_corpus_runner.py`) | The run manifest carries the scoped report and the claim package (`output.celf_conformance`, `output.celf_claim_package`); the cELF gate refusal names the failing rule codes and the tested scope.                                       |
| UI (Corpus Builder)                            | The publication snapshot reads the same report; a passing scoped result is never rendered as an unqualified conformance claim.                                                                                                            |
| Static site (`site_publication.py`)            | The site's conformance block is a scoped projection: tested scope, contract versions, per-rule outcomes, limitations, the candidate-claim list, and `full_conformance: false`. A static site is a derivative projection, never a release. |
| README / this document                         | The reporting contract in prose.                                                                                                                                                                                                          |

## Acceptance (T16)

The acceptance test feeds clean files with deliberately missing behavioral
evidence, a lost selector, an unknown extension and an invalid vocabulary,
and requires that no incomplete scope receive a full conformance label. It
also compares diagnostics across the surfaces above and round-trips each
claimed profile through the publication writer and reader, verifying
identity, history, nullability, spans, relationships, authorization-sensitive
disclosure and declared redactions. A reader summary alone cannot satisfy
this test — the coverage runs through the real code paths. The current
coverage lives in `tests/test_r16_conformance_labels.py` (the core
invariant) and `tests/test_r16_claim_package_and_disposition.py` (the claim
package and the release disposition).
