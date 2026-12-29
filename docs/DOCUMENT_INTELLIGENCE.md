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

# Document Intelligence and Semantic Content Graph

DerridAI's Document Intelligence subsystem analyzes a complete reviewed document before record-level metadata enrichment. Its purpose is to recover document-scale linguistic structure that is difficult to reconstruct from isolated Records: entity aliases, coreference clusters, quotations, candidate quotation speakers, and optional event annotations.

Document Intelligence is **derived, rebuildable state**. It does not change the cELF authority model:

- an entity mention is not evidence that the entity is a speaker, position holder, target, author, or referent;
- a BookNLP quotation-speaker prediction is a model-derived prompt hint, not a confirmed attribution;
- a graph edge is not documentary evidence;
- human confirmation never rewrites the derivation history of the model output that prompted it;
- canonical Records, FieldAssertions, EvidenceRefs, reviewed decisions, and publications remain authoritative.

The implementation deliberately separates the **Semantic Content Graph** from the cELF **Research Object Graph**. The Research Object Graph shows provenance and scholarly-object relationships such as SourceDocument → RecordRevision → FieldAssertion → evidence/claims. The Semantic Content Graph is a rebuildable analytical projection over the content of a corpus: characters, people, concepts, works, topics, organizations, places, and relationships among them.

## Corpus Builder pipeline

The relevant build sequence is:

```text
source acquisition
  → bounded extraction/transcription
  → source structure
  → semantic segmentation / Record construction
  → deterministic reviewed-text cleanup
  → Document Intelligence
  → record-local annotation projection
  → metadata-family enrichment
  → review
  → publication
```

Document Intelligence runs after deterministic cleanup so every offset is bound to the same reviewed text used by metadata enrichment. It operates on one conserved whole-document text assembled from the Records, not on one Record at a time.

The build records a SHA-256 of that complete text. Each Record projection also records a SHA-256 of its text. Human text edits immediately discard the affected record-local NLP projection. The retained document analysis remains available for audit but is reported as **stale** until rerun. A stale run is never projected into the current Semantic Content Graph.

Version 2 annotation runs additionally bind a derived documentary-context epoch and a unique analysis ID. `corpus_document_context.py` maintains one hash and source-order ordinal per Record in the build's SQLite store. Text, source identity/locators, extraction text, and topology changes advance the epoch transactionally with canonical writes; metadata-only changes, revision-only changes, and equivalent full snapshots do not. The projection stores hashes and identifiers, not another copy of source text, and can be rebuilt. Repair invalidates old epoch bindings conservatively.

The analyzer's input snapshot must match that context before execution. A change during analysis leaves the retained result visibly stale and prevents installation of current Record annotations. Local annotations also bind their own documentary fingerprint. Metadata routing checks the context and latest successful analysis ID before using quotation/entity hints, without loading all Records. A text change elsewhere in the document can therefore invalidate coreference or speaker hints even when the current Record's own text is unchanged.

Record split/merge operations do not make a provider result authoritative. A rerun remaps fresh whole-document annotations to the current topology. Legacy successful checkpoints lacking an exact context binding remain inspectable but require **Reanalyse document** before reuse. A rerun that fails before its checkpoint save records an unavailable checkpoint and invalidates current graph projections rather than making an older success appear to be the new result; a failure confined to the post-save graph/summary tail keeps the saved analysis and reports the partial failure as a warning. Provider output cannot replace server-owned source identity, text digests, offset maps, or contract version.

## Providers

`api/app/document_intelligence.py` owns the provider-neutral contract. Provider-native output is normalized before the Corpus Builder or metadata prompts can use it.

### spaCy (universal baseline)

spaCy runs inside the API and is what **Automatic** (the default) uses unless BookNLP is set up for an English document. English, French, and Latin work out of the box. English and French use the small official `en_core_web_sm` and `fr_core_news_sm` pipelines; Latin uses LatinCy `la_core_web_sm`, a spaCy pipeline trained across academic/classical Latin corpora and treebanks with morphology, lemmatization, POS, dependency, sentence, and NER components. Other languages are explicit managed resources rather than image dependencies: an administrator installs a spaCy language pack before analysis needs that language. A language resolves to, in order: an explicit `SPACY_MODEL_<LANG>` override, an administrator-installed spaCy language pack, the bundled English/French/Latin default when applicable, then the multilingual `xx_ent_wiki_sm` entity model when that optional pack is installed. The reported model name says which was used, including `(multilingual fallback)`; with none available the analysis is `unavailable`, never silently empty. It does **not** pretend to provide BookNLP-style pronominal coreference or quotation attribution.

### BookNLP

BookNLP is an optional **English-only** enhancement (BookNLP 1.0.8 accepts no other language) that adds pronominal coreference and quotation-speaker attribution. It runs in the optional `document-nlp` Compose service, isolated from the main API Python environment. The worker normalizes:

- entity mentions and BookNLP coreference IDs;
- aliases / canonical display names;
- quotation spans;
- candidate quotation-speaker clusters;
- optional event output when explicitly enabled.

The main API never imports BookNLP.

The worker is intentionally configured with `model="custom"` and never downloads models itself. Approved model artifacts are mounted read-only; they come either from an installed language pack (below) or from explicit `BOOKNLP_*` paths.

Required environment variables for BookNLP are:

```text
BOOKNLP_ENTITY_MODEL
BOOKNLP_COREF_MODEL
BOOKNLP_QUOTE_MODEL
```

Optional integrity pins:

```text
BOOKNLP_ENTITY_SHA256
BOOKNLP_COREF_SHA256
BOOKNLP_QUOTE_SHA256
```

When an expected SHA-256 is supplied, the worker verifies that artifact before loading the BookNLP pipeline; a mismatch makes the worker unready and the provider unavailable. The computed digests are always returned in model provenance even when no expected digest is configured.

Other optional settings:

```text
BOOKNLP_SPACY_MODEL=en_core_web_sm
DOCUMENT_NLP_TIMEOUT_SECONDS=900
```

The paths supplied in the `BOOKNLP_*` variables must point to files visible inside the worker (normally below `/models/booknlp`). The host directory `./data/models/booknlp` is mounted read-only at that location.

To enable it:

```bash
DOCUMENT_NLP_BASE_URL=http://document-nlp:8090 \
docker compose --profile document-nlp up -d --build
```

**Automatic** (the default) uses BookNLP only for a language with a configured worker and otherwise spaCy, without a warning; if a configured worker fails it falls back to spaCy with a warning. **spaCy only** skips BookNLP. **BookNLP only** never falls back: when no ready worker serves the document's language, Document Intelligence is recorded as unavailable with the reason (`provider_not_configured`, `language_unsupported` or `provider_unavailable`), and the corpus build continues.

### Language packs

English, French, and Latin small spaCy pipelines are bundled with the API and require no setup. Latin is provided by LatinCy rather than an official Explosion model because spaCy's current model catalogue does not publish a trained Latin pipeline; LatinCy supplies the morphology, lemmatization, POS, parsing, sentence segmentation, and NER needed for scholarly/classical Latin work. Administrators install additional or larger models on demand under **Settings → System → Language packs**.

The built-in catalogue contains only models DerridAI can actually run. It no longer includes reference-only Propp or LLpro rows. Current administrator-installable entries are the pinned spaCy 3.8 model wheels, the multilingual entity fallback, and the two approved English BookNLP packs; LatinCy is shown in the same catalogue as **Bundled**.

| Pack                                                                                                                                    | Language     | Engine        | Delivery              |
| --------------------------------------------------------------------------------------------------------------------------------------- | ------------ | ------------- | --------------------- |
| LatinCy `la_core_web_sm` 3.9.8                                                                                                          | la           | spaCy 3.8     | bundled               |
| spaCy `md` / `lg` models (24 languages: ca, da, de, el, en, es, fi, fr, hr, it, ja, ko, lt, mk, nb, nl, pl, pt, ro, ru, sl, sv, uk, zh) | per language | spaCy 3.8     | administrator install |
| spaCy multilingual entities (`xx_ent_wiki_sm`)                                                                                          | any          | spaCy 3.8     | administrator install |
| BookNLP English, big models                                                                                                             | en           | BookNLP 1.0.8 | administrator install |
| BookNLP English, small models                                                                                                           | en           | BookNLP 1.0.8 | administrator install |

The current official spaCy trained-pipeline catalogue has no Arabic, Bengali, or Hindi pipeline packages. DerridAI therefore does not advertise non-existent packs for those languages. They may use the multilingual entity fallback, an administrator-provided compatible custom spaCy pack, or a future maintained trained pipeline once one is available. A legacy Bengali spaCy-v2 model and NER-only Arabic community packages are deliberately not built into the current spaCy-3.8 baseline.

Managed spaCy packs install pinned wheels from their published sources. DerridAI downloads them over HTTPS, refuses redirects off HTTPS, bounds their size, checks SHA-256, and extracts only the model data directory; package Python code is not extracted or imported. Japanese and Chinese packs need Sudachi and pkuseg, which the API image installs. A pack whose Python requirements are missing is shown as unavailable rather than installable. LatinCy is different: its pipeline includes registered custom spaCy components, so its pinned model and dependencies are installed into the API image and loaded as a normal bundled package instead of being passed through the data-only runtime pack extractor.

Each managed install is a cancellable background job. Files are staged and only become active after validation; a failed or cancelled install leaves the previous pack untouched. BookNLP pack artifacts are read from the worker's read-only model mount, and explicit `BOOKNLP_*_MODEL` paths still take precedence.

Administrators can add catalogue entries as JSON (pack ID, ISO 639 language, engine, label, source, license, and model files with HTTPS URL, SHA-256 and size). Custom spaCy entries use one `wheel` file; BookNLP entries use `entity`, `coref`, and `quote`. Custom entries are stored in `<models>/catalog.custom.json`. An installed BookNLP pack routes its language to the generic worker, but upstream BookNLP only runs English; a pack for another language needs a worker for it (`DOCUMENT_NLP_BASE_URL_<LANG>`).

### Languages

Upstream BookNLP models are English-only, so the bundled worker defaults to `BOOKNLP_LANGUAGE=en`. Languages are routed per worker rather than assumed:

```text
DOCUMENT_NLP_BASE_URL        # generic worker
DOCUMENT_NLP_LANGUAGES=en    # languages the generic worker serves
DOCUMENT_NLP_BASE_URL_FR     # a worker for French (likewise _DE, _ES, ...)
```

A language-specific URL wins over the generic one. Any worker for another language must implement the same `/analyze` request and normalized response contract (entities, coreference clusters, quotations, characters, model provenance) and must be backed by approved, mounted artifacts for that language; set `BOOKNLP_LANGUAGE` on the bundled worker only when its artifacts and BookNLP runtime actually support that language. Without a configured worker, that language's analysis is unavailable under **BookNLP** and uses spaCy under **Auto**. Provider-specific fields never enter Records.

## Build profiles

Corpus Builder exposes four Document Intelligence profiles:

| Profile                 | Intended use                                                                                            |
| ----------------------- | ------------------------------------------------------------------------------------------------------- |
| Scholarly / non-fiction | People, quotations, aliases/coreference, and inputs for attribution/person/concept/work analysis        |
| Fiction / characters    | Character entities, aliases/coreference, dialogue/quotation speakers, and character-network projections |
| General                 | General entity and quotation analysis without a genre-specific interpretation                           |
| Off                     | Skip whole-document analysis                                                                            |

Provider selection is independent: **BookNLP** (default, no fallback), **Auto**, or **local spaCy**.

BookNLP event annotations are opt-in and experimental. BookNLP's event head is supplied by the same approved entity-tagger artifact, so no separate event-model file is required. Events are not enabled merely because the Fiction profile is selected.

## Normalized annotation state

The retained `document_intelligence` checkpoint contains provider/model/version identity, capabilities, profile, complete-text digest, record offset map, normalized entity clusters, entity mentions, quotations, warnings, and status.

Record-local `document_intelligence` data contains only the compact projection intersecting that Record. It is a prompt/navigation aid and is excluded from canonical publication JSONL. `nlp_candidates` and memory-prefill `memory_hints` suggestions are likewise excluded from publication: they are review aids derived from other Records' reviewed material, never scholarly metadata.

The primary application read interface is GraphQL:

```graphql
query DocumentIntelligence($sourceId: String!, $buildId: String!) {
  source_document(source_document_id: $sourceId) {
    extraction_provenance
    pages {
      total
    }
    source_units(limit: 20) {
      total
    }
  }
  corpus_build(build_id: $buildId) {
    document_intelligence {
      status
      provider
      stale
    }
  }
}
```

`source_document` exposes source identity, extraction provenance, structure, and
bounded extraction-unit reads. `corpus_build.document_intelligence` exposes the
retained whole-document analysis and reports whether current Record text has
made it stale.

The REST read endpoints remain compatibility surfaces and call the same
transport-independent read services:

```text
GET /api/corpus/sources/{source_document_id}
GET /api/pdf/assets/{source_document_id}/blocks
GET /api/pdf/corpus-builds/{build_id}/document-intelligence
```

Commands remain REST. Rerunning Document Intelligence changes persisted derived
state and therefore is deliberately not a GraphQL mutation:

```text
POST /api/pdf/corpus-builds/{build_id}/document-intelligence/rerun
```

The Semantic Content Graph remains a separate derived read surface at
`GET /api/pdf/corpus-builds/{build_id}/semantic-content-graph`. It rebuilds
against current reviewer-presented Records so blind-review sealing is preserved.
The rebuilt graph is persisted per build generation and audience in System
SQLite, so repeated reads inside one generation do not recompute it; any
Record, Document Intelligence checkpoint, or alias change advances the
generation and the next read rebuilds once. Consecutive reads inside one
generation additionally share one bounded in-process traversal index instead
of reloading the build.

Interactive clients use the bounded view instead of the full projection:

```text
GET /api/pdf/corpus-builds/{build_id}/semantic-content-graph/view
    ?q=&types=&relation_kind=all|semantic|observational&focus=<node id>
    &node_limit=(≤250)&edge_limit=(≤1200)&min_mentions=
    &index_offset=&index_limit=(≤200)&index_sort=mentions|degree|records|label
```

It returns type/predicate facets, a ranked node set with the strongest induced
edges (overview) or one entity's neighbourhood with paged relations (focus), a
paged entity index, and explicit `candidate_*`/`truncated_*` counts. Relations
keep `relation_kind`, `authority_status`, supporting fields, and evidence-reference
counts.

Record-centred projections of the same graph support per-Record maps and graph walks:

```text
GET /api/pdf/corpus-builds/{build_id}/records/{record_id}/semantic-map
GET /api/pdf/corpus-builds/{build_id}/semantic-content-graph/nodes/{node_id}
```

Both expand exactly their own requested scope from the same reviewer-presented Records and persist that one projection row; consecutive reads inside one generation reuse a bounded working index instead of rebuilding. Each projection is bounded (local and neighbour nodes, adjacent relations, linked Records, per-node Record lists) and never bulk-materializes the rest of the build. An unknown Record or node is a 404; a read that loses a generation race to a concurrent writer is a retryable 503, never a misleading 404.

## Metadata enrichment

Whole-document annotations are added to metadata prompts only through bounded hints. Typical hints include:

- candidate people present in the Record;
- candidate quotation speakers projected from document-level quotation attribution;
- other named entities relevant to target/referent fields.

The prompt explicitly says these are advisory and are not evidence or proposition ownership. The normal FieldAssertion/evidence/review pipeline remains responsible for any metadata value the LLM proposes.

This is especially important for DerridAI's attribution chain. Coreference can help establish that "he" and "Emmanuel Levinas" are likely the same discourse entity, but it cannot establish that Levinas holds the proposition currently being analyzed.

Entity clusters also feed the semantic identity registry as advisory aliases. A person cluster can resolve an otherwise unresolved reviewer edit (`Derrida` → `Jacques Derrida`) to the same value, but only when the names are compatible. A pronoun in the cluster is never a name, and a cluster never overrides a deterministic difference or a reviewed identity. A Record projection bound to other text is ignored. Provider, model and cluster ids are kept as provenance.

## Semantic Content Graph

`api/app/semantic_content_graph.py` builds a derived graph from current Records plus a non-stale Document Intelligence run.

Node types currently include:

- `character` (PERSON clusters under the Fiction profile);
- `person`;
- `concept`;
- `work`;
- `topic`;
- `organization`;
- `place`;
- generic `entity` when a provider category has no stronger normalized mapping.

Nodes are semantic identities, not strings. Metadata values resolve through the build's semantic identity registry (reviewed alias sets and reviewed values) and each field's value-matching policy, so `J.P. Dingus` and `JP Dingus`, or `pushing the boundaries` and `push the boundaries` when a lemmatizer is installed, share one node. Each node keeps:

- `surface_forms`: every surface observed for it;
- `aliases`;
- `canonical_value_key` and `identity_id` (when a reviewed identity names it);
- `identity_version`;
- `cluster_ids`, for provider provenance.

The display label prefers a reviewed value, then a reviewed alias set's preferred form, then the provider's canonical label, then the most-supported surface. Merging is conservative:

- Two identities a reviewer established as distinct never merge.
- Identities stay scoped by kind: a person is never merged into a concept.
- BookNLP characters that share a name stay apart.
- spaCy's surface clusters merge when they are one identity; the merged cluster's old node id still resolves through `node_aliases`.

Record metadata is never rewritten by the projection.

The graph deliberately distinguishes two kinds of edges.

### Observational edges

Observational edges report a bounded computational pattern, not a scholarly claim.

Examples:

- `co_occurs` — two indexed/document entities occur in the same Record;
- `dialogue_proximity` — multiple candidate quotation speakers occur in the same Record.

These edges remain `unreviewed`, contain no fabricated source evidence, and are visually distinct in the UI.

### Semantic edges

Where existing canonical metadata already expresses a relationship, the graph projects it rather than asking a second model to reinvent it. Current examples include:

- `position_holder --stance/addresses→ target`;
- `speaker --quotes→ quoted_speaker / quoted_author`;
- `quoted_author --quoted_work→ work`.

A semantic edge carries the authority state, supporting field identities, Record IDs, and available metadata evidence that produced it. Aggregate edges are conservative: one unreviewed occurrence prevents a multi-occurrence edge from being displayed as wholly human-confirmed, and any disputed occurrence makes the aggregate disputed.

The `target` field is polymorphic. The graph reuses an already-resolved person/work/entity node with the same canonical label before falling back to a concept node.

## Record semantic maps

`api/app/record_semantic_map.py` projects the Semantic Content Graph around one Record or one node.

A **Record map** contains the Record's local nodes (nodes whose Record coverage includes it, plus endpoints of relations it supports), its in-Record relations, bounded outward relations to neighbouring nodes, and **linked Records**. Linked Records are ranked deterministically by shared nodes weighted by inverse Record frequency, with a shared semantic relation weighted above a node and plain POS terms weighted below entities. The map also returns the Record's annotation mentions as exact offsets into the current Record text, with the layer (`entity`, `quotation`, `ner`, `pos`) and tag that produced each.

A **node neighbourhood** contains the node, its adjacent relations (semantic first), its neighbours, and every Record in which it occurs or takes part in a relation.

The Record-level **POS/NER term layer** is stored in `nlp_candidates.terms` by `nlp_annotations.annotate_record`: named entities plus proper-noun and noun runs, bounded per Record and bound to the Record-text digest. It is computed whenever a spaCy pipeline for the Record language is installed, whether or not a schema field declares POS/NER tags. Each term keeps its exact `text`, `start` and `end`, and may carry a derived `identity_text`: the name identity of a PERSON entity, or the noun/verb lemmas of a POS run. It is omitted when the pipeline produced no lemmas. A term joins a node by surface first, then by that identity (a person's name identity, or a concept's lemma identity); the rest become `term` (POS) or entity-type nodes that link Records only by shared surface or identity text. Terms are navigation aids and never metadata values, prompt authority, or evidence; `nlp_candidates` remains excluded from publication.

Each layer reports `ok`, `stale` (Record text changed after annotation, or the document run is stale), `missing` (not analysed yet), or `unavailable`. Stale or missing layers contribute no mentions or term nodes.

## Fiction workflow

With the **Fiction / characters** profile, PERSON coreference clusters become Character nodes. The review surface provides a searchable complete character/entity index and an interactive graph.

The index exposes canonical character names, aliases, mention counts, and Record coverage. The graph can show observational co-occurrence and dialogue proximity without pretending these automatically mean friendship, kinship, opposition, or conversation addressee.

Stronger literary relationships must be evidence-bound semantic relations rather than inferred from proximity alone.

## Scholarly and non-fiction workflow

The default scholarly schema already indexes `persons`, `concepts`, and `works_referenced`. Document Intelligence contributes document-scale person identity/coreference and quotation context; normal metadata enrichment remains responsible for philosophical concepts and attribution.

The resulting index exposes every current Person, Concept, Work, Topic, and provider-derived entity. Existing scholarly attribution fields project evidence-aware edges into the relationship map.

This design lets DerridAI show, for example, that a Record represents a Heidegger position whose target is a concept, while preserving the distinction between document author, textual speaker, quotation speaker, and position holder.

## Review UI

Record Review includes an **Entities & relationships** panel after the Document Intelligence stage.

It provides:

- server-side search, entity-type facets, relation-kind and minimum-mention filters, and a density control;
- a paged, sortable entity/concept index covering every matching entity, not only nodes visible in the diagram;
- an interactive, zoomable force-directed map with neighbourhood exploration and a breadcrumb trail;
- a selected-node inspector with aliases, mention/Record/connection counts, and relations grouped by semantic versus observational, carrying authority status and evidence-reference counts;
- visually distinct semantic, observational, and disputed edges;
- a stale-analysis warning and explicit **Reanalyse document** action after reviewed-text changes.

The diagram renders at most 250 entities from the bounded view and reports what it omitted; the paged index remains the complete route to every entity.

Each Record's inspector also has a **Semantic map** tab that shows the Record map, its annotated text, and its linked Records, and lets the reviewer walk node → node and node → Record across the corpus with a back-tracking exploration path.

## Publication and interoperability

Normalized provider output and the Semantic Content Graph are implementation artifacts, not additional first-class cELF objects. They therefore remain outside canonical JSONL Records.

The graph can later be exported in JSON/GraphML/JSON-LD/RDF as a derived analytical artifact, but every semantic relationship must remain resolvable to its current Record/revision/evidence provenance when that relationship is presented as a scholarly assertion.

Graph traversal may later assist retrieval. A graph edge must never substitute for EvidenceRef resolution or become a citation source.

## Invariants

Tests and future implementations must preserve these rules:

1. Provider annotations never directly confirm a FieldAssertion.
2. Provider output never becomes documentary evidence merely because offsets match source text.
3. Whole-document and Record-local offsets are hash-bound to the text analyzed.
4. Reviewed-text changes invalidate text-bound projections.
5. Blind second-opinion values cannot leak through graph projections.
6. Observational graph edges are not relabelled as semantic relationships.
7. Semantic edge authority cannot exceed the weakest unresolved/disputed support aggregated into that edge.
8. Canonical publication JSONL excludes `nlp_candidates` and `document_intelligence`.
9. Missing BookNLP is non-fatal to Corpus Builder.
10. The worker and corpus builds never download models; only an administrator's language-pack install does, and only pinned, digest-verified files become active.
