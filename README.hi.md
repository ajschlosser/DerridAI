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

# DerridAI

![DerridAI लोगो](https://repository-images.githubusercontent.com/1336867942/1ef2d928-ee57-480e-addb-5caf6acc1754)

[English](README.md) · [Français](README.fr.md) · [Español](README.es.md) · [Português](README.pt.md) · [Deutsch](README.de.md) · [Italiano](README.it.md) · [Magyar](README.hu.md) · [Русский](README.ru.md) · [हिन्दी](README.hi.md) · [বাংলা](README.bn.md) · [العربية](README.ar.md) · [简体中文](README.zh-CN.md)

DerridAI एक local-first, provenance-preserving शोध वातावरण है, जिसका उपयोग विद्वतापूर्ण corpora बनाने, समीक्षा करने, खोजने और उन पर प्रश्न चलाने के लिए किया जाता है। यह एक ही Docker अनुप्रयोग में source ingestion, human-in-the-loop corpus निर्माण, evidence-bound metadata enrichment, derived vector/search indexes और evidence-grounded retrieval-augmented generation (RAG) को एक साथ लाता है।

DerridAI **cELF 1.0 — Capta-Enriched Locatable Factum** का मूल reference implementation भी है। cELF AI-सहायित documentary research के लिए provenance-preserving information architecture परिभाषित करता है। DerridAI source identity, record identity और revision, metadata assertions, evidence, generated claims और support bindings को अलग-अलग audit करने योग्य रूप में रखता है, न कि उन्हें एक opaque vector store में मिला देता है।

वर्तमान संस्करण: **0.83.0 — Haverhill** ([release notes](docs/notes/0.83.0.md)). यह README Haverhill release का वर्णन करता है।

## DerridAI क्या करता है

- **विविध स्रोतों को प्राप्त और ingest करता है।** PDF, plain text, RTF, DOCX, images और audio अपलोड करें; URL और Project Gutenberg सामग्री import करें; या Corpus Capture के माध्यम से Wikidata, Project Gutenberg और Wikisource adapters जैसे provider adapters से कार्य खोजें और प्राप्त करें। Ingestion media-specific safety/resource limits लागू करता है और extractor/tool/version provenance सुरक्षित रखता है।
- **माध्यम के अनुसार corpus बनाता है।** Corpus Builder source registration, extraction/transcription, source-unit mapping, structure/segmentation, enrichment, record construction, review और publication को अलग stages में रखता है। Controls और evidence coordinates source medium के अनुसार बदलते हैं; PDF/page semantics हर source पर लागू नहीं किए जाते। वही workflow native corpus CLI के द्वारा headless भी चल सकता है, जो हर build के लिए pipeline bindings को freeze करता है और reproducibility manifest लिखता है।
- **cELF provenance और field authority सुरक्षित रखता है।** Canonical `FieldAssertion` records derivation, evaluation, authority, value state, confidence, evidence, actor/model, stable field identity और record revision को अलग-अलग दर्शाते हैं। Human confirmation model या deterministic provenance को मिटाती नहीं है।
- **Evidence को context में रखकर records की समीक्षा करता है।** Reviewer text और metadata संपादित कर सकते हैं, `SourceSpan` और दूसरे records की evidence देख सकते हैं, revisions की तुलना कर सकते हैं, semantic maps और relationships में जा सकते हैं, suggestions स्वीकार/अस्वीकार कर सकते हैं और auditable decisions के साथ publish कर सकते हैं। Optimistic saves UI को responsive रखते हैं और एक ही record पर conflicting writes को serialize किया जाता है।
- **Configurable metadata schemas और reviewed precedents का उपयोग करता है।** Schemas stable fields, types, controlled values, evidence/review rules, POS/NER hints, field scope, model guidance और retrieval policy परिभाषित करते हैं। Reviewed examples सीमित, evidence-linked precedents बन सकते हैं, लेकिन वे canonical reviewer decisions को replace नहीं करते।
- **Optional Document Intelligence जोड़ता है।** Provider-neutral derived analysis layer entities, coreference, quotation-speaker information और semantic-content relationships प्रदान कर सकती है। छोटे English और French spaCy models तथा academic/classical Latin के लिए LatinCy bundled हैं; अन्य digest-verified language packs administrator-managed हैं, और isolated BookNLP worker एक optional English enhancement बना रहता है। ये annotations rebuildable analysis रहते हैं, source evidence या corpus authority नहीं बनते।
- **Derived projections में search करता है, corpus authority से अलग रखते हुए।** ChromaDB embedded या HTTP-server mode में rebuildable semantic/search projections और caches रखता है। Dense, lexical और MMR retrieval, reciprocal-rank fusion, filters, language routing और bounded cross-encoder reranking उपलब्ध हैं।
- **Evidence-grounded Research/RAG चलाता है।** Research hybrid retrieval, reranking, selected-evidence mode, evidence budgets, optional Record-size-aware retrieval sizing, streamed/cancellable generation, deterministic citation rendering, claim/support persistence, claim validation, response/claim memory और LLM grading का समर्थन करता है। Research बातचीत threads के रूप में organized होती हैं, turn-bound evidence inspection, explicit follow-up scoping और deterministic MLA 9 citations के साथ। Incomplete provenance वाले records evidence से बाहर रखे जाते हैं; उन्हें चुपचाप valid support नहीं माना जाता।
- **Portable research sites publish करता है।** Works immutable static snapshots export कर सकता है — Works/Record browsing, metadata filters, local annotations, keyword/semantic/hybrid search, browser-ready vectors या local Transformers.js indexing, reader-configured generation providers और evidence-grounded Research के साथ। Generated answers deterministic inline citations को संबंधित evidence से जोड़ते हैं, और published interface का अपना Vue entrypoint है जो framework-neutral DerridAI SDK पर बना है।
- **AI pipelines को inspect और configure करता है।** Pipeline Studio server-owned workflow purpose, strategy family और scholarly effect को अलग करता है; typed stage inputs/outputs, resolved wiring, versioned definitions और assignments, traces, scope/latency/complexity metrics, retrieval tuning ports, non-persistent comparison और fixed-case benchmarks दिखाता है। Retrieval, memory, metadata-precedent, reviewer-evidence, recovery, segmentation और enrichment stages स्पष्ट रूप से configure किए जा सकते हैं, जबकि provenance/authority gates structural constraints बने रहते हैं।
- **API transports को जिम्मेदारी के अनुसार अलग करता है।** REST commands और mutations का मालिक है; read-only cELF-aware GraphQL façade typed reads देता है; authenticated WebSocket plane realtime operation notifications भेजता है। Realtime messages कभी canonical state नहीं होते और clients REST/GraphQL से resynchronize कर सकते हैं।
- **Controlled multi-user research का समर्थन करता है।** Built-in Administrator और Researcher roles के साथ researcher-safe custom roles UI और API दोनों में enforce होते हैं। Researcher-visible source text API boundary पर summarize होता है, jobs owner-scoped होते हैं और administrator-only corpus/system mutations उपलब्ध नहीं होते।
- **Long-running work को observable और pages को data changes के दौरान usable रखता है।** Corpus builds, LLM review, RAG, grading, imports, model/language-pack work और vector upserts cancellable operations के रूप में durable snapshots/history और realtime progress के साथ दिखाई देते हैं। Resource-change notifications, WebSocket state को authoritative बनाए बिना canonical refetch trigger करते हैं, और progressively loaded workspaces उपयोगी content बनाए रखते हैं, failures isolate करते हैं और stale responses reject करते हैं।
- **Accessible और multilingual interface देता है।** English और Canadian French first-class UI locales हैं और key parity enforce की जाती है; README coverage इससे अधिक भाषाओं में है। WCAG 2.2 AA, keyboard access, visible focus, reflow, reduced motion, forced colors/high contrast और long-string/localization checks release criteria हैं। Help Center search-first, role-aware और bookmarkable है और इसमें task shortcuts, route guidance, workflow FAQs तथा technical/plain-language glossary शामिल हैं।
- **Research environment का backup रखता है।** Backup/restore workspaces, audit history, provider profiles, source assets, system/provenance state और Chroma collections/embeddings को शामिल करता है।

## वर्तमान `master`

नीचे दिया गया सारांश Haverhill release का वर्णन करता है।

- **Research अब एक thread workspace है।** Date के अनुसार grouped persistent threads isolated runs की जगह लेते हैं; हर turn में एक ही inspect control होता है — provenance-bound evidence और claim inspection के साथ — साथ में thread के अंदर search, owner-scoped pins, export, turn comparison और explicit follow-up scoping। जवाब deterministic रूप से MLA 9 में cite होते हैं, generated Works Cited के साथ।
- **Research grounding अधिक सख़्त है।** User intent inferred scope पर प्राथमिकता पाता है, explicit multi-work scope का पालन होता है, pinned evidence अपने preset में रहता है, और generation contract — output shape, evidence markers, insufficiency traceability — answer accept होने से पहले validate होता है।
- **Generation engine के लिहाज़ से flexible है।** Ollama-native या कोई भी OpenAI-compatible endpoint (जैसे local Basalt server) neutral reasoning-effort setting के साथ generation चला सकता है, जबकि embeddings Ollama पर रहते हैं — अब default qwen3-embedding:0.6b, bge-m3 drop-in fallback के रूप में।
- **Corpus Builder साफ़ cancel होता है और headless चल सकता है।** Cooperative cancellation हर unbounded build pass तक reach करती है, Document Intelligence का "none" profile माना जाता है, live progress उसी pass को नाम देता है जो असल में चल रहा है, और native corpus CLI frozen pipeline bindings से reproducibility manifests बनाता है।
- **Memory और lifecycle hardening पूरे application में फैला है।** Chroma, Research और Response Library scans bounded और paged हैं, job histories demand-loaded होती हैं, single-sync admission atomic है, cancellation race-free है, और दो-pass codebase audit ने सभी source areas में correctness और provenance defects ठीक किए।
- **Frontend router-first और progressively loaded है।** Router-owned navigation हर workspace को cover करती है, progressive loading refresh के दौरान उपयोगी सामग्री बनाए रखता है, state ownership domain-scoped है with per-account browser isolation, reactive invalidation DOM sweeps की जगह लेता है, और legacy runtime पूरी तरह retire हो चुका है।
- **Documentation और audits ने cycle बंद किया।** एक documentation review ने stale contracts ठीक किए और shipped Research requirements (PRD-RES-020…025) दर्ज किए, legacy DOM baselines regenerate हुए, AGENTS.md refresh हुआ, और 12 भाषाओं की README family sync की गई।

पूरी feature reference के लिए [User Guide](docs/USER_GUIDE.md) देखें।

## cELF traceability model

DerridAI का scholarly data model authoritative documentary/scholarly state और rebuildable computational projections के बीच cELF distinction का पालन करता है। Full traceability में conceptual path यह है:

```text
SourceDocument
  -> SourceSpan
  -> Record
  -> RecordRevision
  -> FieldAssertion
  -> Evidence Acquisition
  -> EvidenceRef
  -> EvidencePacket
  -> GenerationRun
  -> GeneratedClaim
  -> SupportBinding
```

इससे generated claim को उसके support, evidence, record revision, source span और source document तक पीछे audit किया जा सकता है। Embeddings, retrieval rank, reranker scores, caches, UI state और अन्य operation-specific values derived state रहते हैं; वे source record की intrinsic properties नहीं बनते।

Normative cELF 1.0 specification के लिए [SPECIFICATION.md](SPECIFICATION.md) देखें।

## Architecture

DerridAI की top-level dependency और authority boundaries ये हैं:

```mermaid
flowchart LR
    Browser["web · Vue 3 browser application"]

    subgraph API["api · FastAPI"]
        REST["REST commands और mutations"]
        GQL["GraphQL read façade"]
        WS["WebSocket notifications"]
        Reads["cELF read services"]
        Domains["Corpus · Research · Pipelines · Jobs"]
    end

    Canonical["Canonical scholarly state<br/>sources · records · revisions · assertions · evidence"]
    System["Server-owned durable state<br/>SQLite"]
    Chroma["Derived/rebuildable projections<br/>Chroma + embeddings + caches"]
    Providers["LLM / embedding providers"]
    NLP["Optional document-nlp worker"]

    Browser --> REST
    Browser --> GQL
    Browser <-->|bounded events| WS
    REST --> Domains
    REST --> Reads
    GQL --> Reads
    Reads --> Canonical
    Reads -. query derived projections .-> Chroma
    Domains --> Canonical
    Domains --> System
    Domains -. index / retrieve .-> Chroma
    Domains --> Providers
    Domains -. change notifications .-> WS
    Domains -. bounded reviewed text .-> NLP
    NLP -. derived annotations .-> Domains
```

किसी subsystem के अंदर काम करने वाले developers के लिए local maps इस overview से अधिक विशिष्ट हैं:

- [Backend application map](api/app/README.md)
- [Backend test architecture](tests/README.md)
- [Computational pipelines](api/app/pipelines/README.md)
- [Frontend workspace](web/README.md)
- [Frontend application map](web/src/README.md)
- [Frontend domain layer](web/src/domain/README.md)
- [Frontend components](web/src/components/README.md)
- [Frontend API clients](web/src/api/README.md)
- [Corpus Builder frontend feature](web/src/features/corpus-builder/README.md)
- [Corpus Builder components](web/src/components/corpus-builder/README.md)
- [Pipeline Studio components](web/src/components/pipelines/README.md)
- [Frontend test architecture](web/tests/README.md)

### क्षेत्र के अनुसार योगदान

| यदि आप बदलना चाहते हैं…             | यहाँ से शुरू करें                                                                                                                                                                        |
| ----------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Backend/domain behavior             | [`api/README.md`](api/README.md) → [`api/app/README.md`](api/app/README.md)                                                                                                              |
| Frontend route/workspace behavior   | [`web/README.md`](web/README.md) → [`web/src/README.md`](web/src/README.md)                                                                                                              |
| Reusable UI या Storybook components | [`web/src/components/README.md`](web/src/components/README.md)                                                                                                                           |
| Corpus Builder                      | [`web/src/features/corpus-builder/README.md`](web/src/features/corpus-builder/README.md) और [`web/src/components/corpus-builder/README.md`](web/src/components/corpus-builder/README.md) |
| Pipeline Studio                     | [`api/app/pipelines/README.md`](api/app/pipelines/README.md) और [`web/src/components/pipelines/README.md`](web/src/components/pipelines/README.md)                                       |
| Tests / CI ownership                | [`tests/README.md`](tests/README.md) और [`web/tests/README.md`](web/tests/README.md)                                                                                                     |

किसी refactor से पहले [`docs/CODE_READABILITY.md`](docs/CODE_READABILITY.md) पढ़ें। इसमें naming, documentation, nesting और provenance-preservation conventions तथा legacy/derived-state code के मुख्य traps दर्ज हैं।

### Runtime services

- `web` — Vue 3, TypeScript, Pinia, Vue Router, Vite, PDF.js और nginx। यह browser application है; `/api/` को proxy करता है और REST, GraphQL तथा realtime notifications उपयोग करता है। Storybook optional development profile है।
- `api` — Python 3.12, FastAPI, Strawberry GraphQL, ChromaDB client, PyMuPDF, sentence-transformers और spaCy। यह authentication, source/corpus operations, cELF reads, provenance, RAG, pipelines, jobs और system state के लिए authoritative application boundary है।
- `document-nlp` — English Document Intelligence के लिए optional isolated BookNLP worker। यह bounded reviewed text प्राप्त करता है और corpus authority नहीं रखता।
- `chroma` — optional HTTP Chroma server। Embedded `PersistentClient` default है; दोनों modes derived search/vector projections रखते हैं।
- `ollama` — optional local Ollama service। DerridAI host पर पहले से चल रहे Ollama या किसी configured OpenAI-compatible endpoint का उपयोग भी कर सकता है।

Default Compose stack `web` और `api` शुरू करता है; अन्य services optional profiles या external providers हैं।

### Authority और persistence

DerridAI सभी stores को समान authority नहीं देता:

- **Canonical scholarly state** — source assets/identity, records और revisions, field assertions, review decisions, exact evidence/support bindings और publication state।
- **Server-owned durable state** — authentication तथा system/provenance/job/pipeline state SQLite में `./data` के अंतर्गत।
- **Derived/rebuildable state** — Chroma indexes, embeddings, metadata-exemplar projections, retrieval scores, semantic-content projections, Document Intelligence output और caches।
- **Browser workspace state** — local preferences और unsaved workspace state, corpus authority से अलग।

### Transport split

- **REST**: सभी commands और mutations — uploads, review decisions, jobs, publication, administration, backup और restore।
- **GraphQL**: `POST /api/graphql` पर read-only cELF-aware typed query façade; कोई Mutation या Subscription root नहीं।
- **WebSocket**: `WS /api/ws/events` पर authenticated realtime notification plane; कभी source of truth नहीं।

विस्तृत module ownership, persistence boundaries और data flow के लिए [Architecture](docs/ARCHITECTURE.md), [GraphQL](docs/GRAPHQL.md) और [Realtime](docs/REALTIME.md) देखें।

## शुरू करना

ये समर्थित clean-checkout steps हैं।

### 1. Prerequisites

Git, Docker Engine/Desktop (`docker compose` सहित) और एक LLM endpoint स्थापित करें। Default configuration host पर Ollama अपेक्षित करता है।

Default models:

```text
gemma4:e2b
qwen3-embedding:0.6b
```

### 2. Clone और configure करें

```bash
git clone https://github.com/ajschlosser/DerridAI.git
cd DerridAI
cp .env.example .env
```

PowerShell:

```powershell
Copy-Item .env.example .env
```

Docker Desktop + WSL पर `.env` में `HOST_UID` और `HOST_GID` को क्रमशः `id -u` और `id -g` के output पर सेट करें, ताकि bind-mounted SQLite/Chroma files host user की ownership में रहें।

`CHROMA_DATA_ROOT`, `AUTH_DB_PATH`, `SYSTEM_DB_PATH` या `CHROMA_PATH` जैसी DerridAI test-storage variables को shell में globally export न करें; Compose exported variables को file values के container में pass होने से पहले interpolate करता है।

### 3. Models उपलब्ध कराएँ

यदि Ollama host पर चल रहा है:

```bash
ollama pull gemma4:e2b
ollama pull qwen3-embedding:0.6b
```

Default `.env.example` में:

```env
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL=gemma4:e2b
OLLAMA_EMBED_MODEL=qwen3-embedding:0.6b
EMBEDDING_PROVIDER=ollama
```

या optional Compose Ollama service का उपयोग करें:

```bash
docker compose --profile ollama up -d ollama
docker compose exec ollama ollama pull gemma4:e2b
docker compose exec ollama ollama pull qwen3-embedding:0.6b
```

फिर `OLLAMA_BASE_URL=http://ollama:11434` को `.env` में सेट करें।

Generation (chat) और embeddings स्वतंत्र हैं। Ollama default generation engine (`OLLAMA_MODEL`) और default embedding provider (`OLLAMA_EMBED_MODEL`) बना रहता है। किसी भी OpenAI-compatible server — उदाहरण के लिए local [Basalt](https://github.com/jesdga95/basalt) endpoint — से generate करने के लिए `OPENAI_COMPAT_BASE_URL` और `OPENAI_COMPAT_MODEL` सेट करें (bundled `.env.example` में host-run gateway default दर्ज है) और OpenAI-compatible provider profile चुनें, जबकि embeddings Ollama पर रहते हैं। `LLM_REASONING_EFFORT=none` (default) उन engines में default-on reasoning को दबाता है जो default में सोचते हैं, जिससे structured scholarly output deterministic और सस्ता रहता है।

### 4. DerridAI शुरू करें

```bash
docker compose config --quiet
docker compose up -d --build
```

Default endpoints:

- Application: <http://localhost:8181>
- API: <http://127.0.0.1:8000>
- OpenAPI docs: <http://127.0.0.1:8000/docs>

पहली बार launch पर browser में initial administrator account बनाएँ। कोई default credentials ship नहीं किए जाते।

### 5. Installation verify करें

```bash
docker compose ps
curl -fsS http://127.0.0.1:8000/api/live
```

Liveness response में `"ok": true`, application version और उपलब्ध होने पर baked Git commit होना चाहिए।

विस्तृत diagnostic:

```bash
./scripts/diagnose.sh
```

PowerShell:

```powershell
.\scripts\diagnose.ps1
```

### 6. Optional services

```bash
# Local Ollama
docker compose --profile ollama up -d ollama

# Chroma HTTP server (फिर CHROMA_MODE=http सेट करें)
docker compose --profile chroma up -d chroma

# English BookNLP Document Intelligence enhancement
docker compose --profile document-nlp up -d document-nlp

# Storybook development surface
docker compose --profile dev up storybook
```

NLP language packs enable या install करने से पहले [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) देखें।

### 7. Stop या rebuild

```bash
docker compose down

# repository update के बाद
docker compose down
docker compose up -d --build
```

यदि पुरानी release ने `data/` में root-owned files छोड़ी हों, तो supported Unix-like host पर `./scripts/fix-data-permissions.sh` चलाएँ।

## Developer setup

CI Python 3.12 और Node 22 उपयोग करता है।

Backend/test environment:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install -r api/requirements-dev.txt
```

Frontend environment:

```bash
cd web
npm ci --no-audit --no-fund
npx playwright install chromium
cd ..
```

Fast local quality gates:

```bash
ruff check api/app tests scripts/check_frontend_api_contract.py scripts/check_frontend_graphql_contract.py
mypy
python -m compileall -q api/app
pytest -q -n auto --dist=worksteal \
  --ignore=tests/test_frontend_api_contract.py \
  --ignore=tests/test_frontend_graphql_contract.py
pytest -q -m contract tests/test_frontend_api_contract.py tests/test_frontend_graphql_contract.py

cd web
npm run format:repo:check
npm run lint
npm run typecheck
npm run typecheck:tests
npm run test:unit
npm run build:ci
```

`web/` से `npm run format:repo` चलाकर सभी Prettier-supported source, configuration और documentation files format करें। Generated legacy DOM snapshot HTML जानबूझकर excluded है।

Change-aware local gate के लिए दोनों environments install करने के बाद repository root से `scripts/preflight.sh` चलाएँ। यह diff से checks चुनता है और verify करता है कि branch `origin/master` से पीछे नहीं है; browser suites CI-owned रहते हैं।

Browser coverage, Storybook, CI parity और contribution rules के लिए [CONTRIBUTING.md](CONTRIBUTING.md) देखें।

## योगदान का क्षेत्र चुनें

उस भाग के लिए सबसे संकीर्ण architectural map से शुरू करें जिसे आप बदलने जा रहे हैं। इससे किसी focused contribution से पहले पूरे repository को सीखने से बचाया जा सकता है।

| Change area                        | Start here                                                                                                                                                             | Important boundary / common trap                                                                                                          |
| ---------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| Source ingestion और extraction     | [Backend map](api/app/README.md), [ingestion safety](docs/INGESTION_VALIDATION.md)                                                                                     | हर source को inert untrusted data मानें; medium-specific locators और extractor provenance सुरक्षित रखें.                                  |
| Corpus Builder और review           | [Backend application map](api/app/README.md), [frontend feature](web/src/features/corpus-builder/README.md), [components](web/src/components/corpus-builder/README.md) | `corpus/corpus_builder.py` और `PdfCorpusBuilder.vue` orchestration/compatibility owners हैं, नई domain logic के लिए default homes नहीं.   |
| Metadata, assertions और evidence   | [Metadata schemas](docs/METADATA_SCHEMAS.md), [Metadata Memory](docs/METADATA_MEMORY.md), [project context](docs/PROJECT_CONTEXT.md)                                   | Derivation, evaluation, authority, value state, revision और evidence को अलग रखें; इन्हें एक value या flag में flatten न करें.             |
| Research, retrieval और pipelines   | [Pipeline backend](api/app/pipelines/README.md), [Pipeline UI](web/src/components/pipelines/README.md), [architecture](docs/ARCHITECTURE.md)                           | Retrieval scores और indexes derived state हैं. Exact evidence/support binding deterministic scholarly state है.                           |
| REST, GraphQL या realtime          | [Backend map](api/README.md), [frontend API clients](web/src/api/README.md), [GraphQL](docs/GRAPHQL.md), [realtime](docs/REALTIME.md)                                  | REST mutations का मालिक है; GraphQL read-only है; WebSocket messages change signal करते हैं और उनके बाद canonical reads आने चाहिए.        |
| Frontend UI या state               | [Frontend workspace](web/README.md), [application map](web/src/README.md), [domain layer](web/src/domain/README.md)                                                    | User-facing strings को i18n में रखें, WCAG behavior सुरक्षित रखें और शेष compatibility runtime पर नई dependencies से बचें.                |
| Static research sites / SDK        | [Frontend workspace](web/README.md), `web/site/`, `web/sdk/`, `api/app/site_publication.py`                                                                            | Generated `api/app/site_assets/derridai-*.js` files build outputs हैं; इनके TypeScript/Vue sources बदलें और regenerate करें.              |
| Tests और CI                        | [Backend tests](tests/README.md), [frontend tests](web/tests/README.md), [contributing](CONTRIBUTING.md)                                                               | Contract tests broad backend run से जानबूझकर अलग हैं; characterization snapshots केवल समझे-समझे behavior changes के लिए बदलते हैं.        |
| cELF/specification या requirements | [SPECIFICATION.md](SPECIFICATION.md), [requirements](docs/requirements/README.md)                                                                                      | Normative requirement identifiers और traceability सुरक्षित रखें; implementation detail से cELF semantics चुपचाप redefine नहीं होने चाहिए. |

## Repository map

- `api/app/` — FastAPI backend: sources/corpus, cELF read services, GraphQL, realtime, provenance, pipelines, RAG, providers, persistence और jobs।
- `web/src/` — Vue 3 application: views, components, Pinia stores, routing, API clients, realtime client, domain modules और सिकुड़ती isolated legacy compatibility layer।
- `web/sdk/` — framework-neutral TypeScript SDK जो publication loading, local retrieval, citations, annotations, provider injection और Research के लिए है।
- `web/site/` — generated-site Vue entrypoint और portable research-site runtime के लिए compatibility adapter।
- `booknlp-worker/` — optional isolated BookNLP Document Intelligence worker।
- `tests/` — backend, regression, contract, release-consistency और architecture tests।
- `web/tests/frontend/` — Vitest component/domain tests।
- `web/tests/e2e/` — Playwright application, Storybook, accessibility और characterization coverage।
- `docs/` — current architecture/domain contracts और historical release notes।
- `data/` — local runtime state; placeholders को छोड़कर git-ignored। इसका content commit न करें।

## Documentation

वर्तमान behavior का वर्णन करने वाले documents से शुरू करें:

- [User Guide](docs/USER_GUIDE.md) — feature और workflow reference
- [Architecture](docs/ARCHITECTURE.md) — runtime boundaries, authority, persistence और data flow
- [cELF 1.0 specification](SPECIFICATION.md) — normative information model और conformance requirements
- [Project context](docs/PROJECT_CONTEXT.md) — scholarly rationale और implemented/intended capabilities
- [GraphQL](docs/GRAPHQL.md) — read-only cELF query façade
- [Realtime](docs/REALTIME.md) — WebSocket protocol और resynchronization
- [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) — derived linguistic analysis और language packs
- [Source ingestion](docs/INGESTION_VALIDATION.md) — safety, resource limits और extraction fidelity
- [Metadata schemas](docs/METADATA_SCHEMAS.md) — configurable field contracts और model guidance
- [Metadata memory](docs/METADATA_MEMORY.md) — reviewed precedents और authority boundaries
- [FieldAssertion migration](docs/FIELD_ASSERTION_MIGRATION.md) — canonical assertion model और compatibility work
- [Code readability](docs/CODE_READABILITY.md) — naming, documentation, complex-logic और refactoring conventions
- [CONTRIBUTING.md](CONTRIBUTING.md) और [AGENTS.md](AGENTS.md) — development rules और quality gates

Release history [CHANGELOG.md](CHANGELOG.md) और `docs/notes/<version>.md` में है। Version-specific release notes historical records हैं, current architecture या backlog documents नहीं।

## License

DerridAI [GNU Affero General Public License v3.0](LICENSE) के तहत licensed है।

Copyright © 2026 Aaron John Schlosser, PhD. Application में © 2026 The New England Transcendental Club of California भी प्रदर्शित होता है।
