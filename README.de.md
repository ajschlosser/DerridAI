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

![DerridAI-Logo](https://repository-images.githubusercontent.com/1336867942/1ef2d928-ee57-480e-addb-5caf6acc1754)

[English](README.md) · [Français](README.fr.md) · [Español](README.es.md) · [Português](README.pt.md) · [Deutsch](README.de.md) · [Italiano](README.it.md) · [Magyar](README.hu.md) · [Русский](README.ru.md) · [हिन्दी](README.hi.md) · [বাংলা](README.bn.md) · [العربية](README.ar.md) · [简体中文](README.zh-CN.md)

DerridAI ist eine lokal ausgerichtete, provenanzerhaltende Forschungsumgebung zum Erstellen, Prüfen, Durchsuchen und Abfragen wissenschaftlicher Korpora. Die Docker-Anwendung verbindet Quellenaufnahme, Human-in-the-loop-Korpusaufbau, evidenzgebundene Metadatenanreicherung, abgeleitete Vektor-/Suchindizes und evidenzbasierte Retrieval-Augmented Generation (RAG).

DerridAI ist außerdem die ursprüngliche Referenzimplementierung von **cELF 1.0 — Capta-Enriched Locatable Factum**, einer provenanzerhaltenden Informationsarchitektur für KI-gestützte Dokumentforschung. Quellenidentität, Record-Identität und Revision, Metadaten-Assertions, Evidenz, generierte Claims und Support-Bindungen bleiben getrennt prüfbar, statt in einem undurchsichtigen Vektorspeicher zusammenzufallen.

Aktuelle Version: **0.83.0 — Haverhill** ([Release Notes](docs/notes/0.83.0.md)). Dieses README beschreibt die Haverhill-Version.

## Was DerridAI bietet

- **Heterogene Quellen erfassen und importieren.** PDF, Klartext, RTF, DOCX, Bilder und Audio hochladen; URLs und Project-Gutenberg-Material importieren; oder Corpus Capture zur Entdeckung und Beschaffung über Adapter wie Wikidata, Project Gutenberg und Wikisource verwenden. Die Aufnahme wendet medienspezifische Sicherheits- und Ressourcenlimits an und bewahrt Extraktor-/Werkzeug-/Versionsprovenienz.
- **Mediengerechte Korpora bauen.** Corpus Builder trennt Quellenregistrierung, Extraktion/Transkription, Source-Unit-Mapping, Struktur/Segmentierung, Anreicherung, Record-Erzeugung, Review und Veröffentlichung. Bedienelemente und Evidenzkoordinaten richten sich nach dem Medium, statt PDF-/Seitenbegriffe auf alles anzuwenden. Der gleiche Workflow kann auch headless über die native Corpus-CLI laufen; sie friert Pipeline-Bindungen pro Build ein und schreibt ein Reproduzierbarkeits-Manifest.
- **cELF-Provenienz und Feldautorität bewahren.** Kanonische `FieldAssertion`-Records unterscheiden Herleitung, Evaluation, Autorität, Wertestatus, Konfidenz, Evidenz, Akteur/Modell, stabile Feldidentität und Record-Revision. Menschliche Bestätigung löscht Modell- oder deterministische Provenienz nicht.
- **Records mit Evidenz im Kontext prüfen.** Reviewer können Text und Metadaten bearbeiten, `SourceSpan`- und Fremd-Record-Evidenz inspizieren, Revisionen vergleichen, semantische Karten und Beziehungen durchlaufen, Vorschläge annehmen/ablehnen und mit auditierbaren Entscheidungen veröffentlichen. Optimistische Saves halten die UI reaktionsschnell, während konkurrierende Writes desselben Records serialisiert werden.
- **Konfigurierbare Metadatenschemata und geprüfte Präzedenzfälle nutzen.** Schemata definieren stabile Felder, Typen, kontrollierte Werte, Evidenz-/Reviewregeln, POS-/NER-Hinweise, Feldscope, Modellinstruktionen und Retrieval-Policies. Geprüfte Beispiele werden zu begrenzten, evidenzgebundenen Präzedenzfällen für spätere Anreicherung, ohne kanonische Reviewer-Entscheidungen zu ersetzen.
- **Optionale Document Intelligence hinzufügen.** Eine provider-neutrale, abgeleitete Analyseschicht kann Entitäten, Koreferenz, Zitatsprecher-Informationen und semantische Inhaltsbeziehungen liefern. Kleine englische und französische spaCy-Modelle plus LatinCy für akademisches/klassisches Latein sind gebündelt; weitere digest-verifizierte Sprachpakete werden vom Administrator verwaltet, und ein isolierter BookNLP-Worker bleibt eine optionale englische Erweiterung. Diese Annotationen bleiben rekonstruierbare Analyse, nicht Quellenevidenz oder Korpusautorität.
- **Abgeleitete Suchprojektionen verwenden, ohne sie mit dem Korpus zu verwechseln.** ChromaDB speichert rekonstruierbare semantische/Suchprojektionen und Caches im eingebetteten oder HTTP-Server-Modus. Dichtes, lexikalisches und MMR-Retrieval, RRF, Filter, Sprachrouting und begrenztes Cross-Encoder-Reranking stehen dort zur Verfügung, wo sie sinnvoll sind.
- **Evidenzbasiertes Research/RAG ausführen.** Research unterstützt hybrides Retrieval, Reranking, ausgewählte Evidenz, Evidenzbudgets, optionale an der Record-Größe orientierte Retrieval-Skalierung, gestreamte/abbrechbare Generierung, deterministische Zitationsdarstellung, Claim-/Support-Persistenz, Claim-Validierung, Response-/Claim-Memory und LLM-Grading. Research-Konversationen sind als Threads organisiert, mit turngebundener Evidenz-Inspektion, expliziter Follow-up-Eingrenzung und deterministischen MLA-9-Zitationen. Records mit unvollständiger Provenienz werden aus der Evidenz ausgeschlossen, statt stillschweigend als gültige Unterstützung zu gelten.
- **Portable Forschungswebsites veröffentlichen.** Works kann unveränderliche statische Snapshots exportieren — mit Works/Record-Navigation, Metafiltern, lokalen Annotationen, Keyword-/semantischer/hybridischer Suche, browserbereiten Vektoren oder lokaler Transformers.js-Indizierung, vom Leser konfigurierten Generierungs-Providern und evidenzbasiertem Research. Generierte Antworten binden deterministische Inline-Zitate zurück zur entsprechenden Evidenz, und die veröffentlichte Oberfläche nutzt einen eigenen Vue-Einstiegspunkt über dem framework-neutralen DerridAI-SDK.
- **KI-Pipelines inspizieren und konfigurieren.** Pipeline Studio trennt serverseitige Workflow-Zwecke, Strategiefamilien und wissenschaftliche Effekte; zeigt typisierte Stage-Eingänge/-Ausgänge, aufgelöste Verdrahtung, versionierte Definitionen und Zuweisungen, Traces, Umfangs-/Latenz-/Komplexitätsmetriken, Retrieval-Tuning-Ports, nicht persistente Vergleiche und Benchmarks mit festen Fällen an. Retrieval-, Memory-, Metadatenpräzedenz-, Reviewer-Evidenz-, Recovery-, Segmentierungs- und Anreicherungsstufen können explizit gemacht werden, während Provenienz-/Autoritätsgates strukturelle Constraints bleiben.
- **API-Transporte nach Verantwortung trennen.** REST besitzt Commands und Mutationen; eine read-only, cELF-bewusste GraphQL-Fassade komponiert typisierte Reads; eine authentifizierte WebSocket-Ebene liefert Realtime-Operationsmeldungen. Realtime-Nachrichten sind niemals kanonischer Zustand und Clients können aus REST/GraphQL neu synchronisieren.
- **Kontrollierte Mehrbenutzerforschung unterstützen.** Eingebaute Administrator- und Researcher-Rollen sowie anpassbare researcher-sichere Rollen werden in UI und API durchgesetzt. Researcher-sichtbarer Quelltext wird an der API-Grenze zusammengefasst, Jobs sind eigentümergebunden und Admin-only Korpus-/Systemmutationen bleiben gesperrt.
- **Lange Operationen beobachtbar machen und Seiten nutzbar halten, während sich Daten ändern.** Korpus-Builds, LLM-Review, RAG, Grading, Imports, Modell-/Sprachpaketarbeit und Vector-Upserts erscheinen als abbrechbare Operationen mit dauerhaften Snapshots/History und Realtime-Fortschritt. Ressourcenänderungs-Meldungen lösen kanonische Refetches aus, ohne den WebSocket-Zustand autorativ zu machen, und progressiv geladene Workspaces behalten nutzbare Inhalte, isolieren Fehler und verwerfen veraltete Antworten.
- **Barrierefreie, mehrsprachige Oberfläche bereitstellen.** Englisch und kanadisches Französisch sind First-class-Lokalisierungen mit erzwungener Schlüsselparität; die README-Abdeckung ist breiter. WCAG 2.2 AA, Tastaturzugriff, sichtbarer Fokus, Reflow, reduzierte Bewegung, Forced Colors/High Contrast sowie Long-string-/Lokalisierungstests sind Freigabekriterien. Das Help Center ist such-first, rollenbewusst und per Lesezeichen nutzbar und enthält Task-Shortcuts, Routen-Hinweise, Workflow-FAQs sowie ein Glossar in technischer und leichter Sprache.
- **Forschungsumgebung sichern.** Backup/Restore umfasst Workspaces, Audit-Historie, Providerprofile, Quellenassets, System-/Provenienzstatus und Chroma-Collections inklusive Embeddings.

## Aktueller Stand von `master`

Die folgende Zusammenfassung beschreibt die Haverhill-Version.

- **Research ist ein Thread-Arbeitsraum.** Persistente, nach Datum gruppierte Threads ersetzen isolierte Runs; jeder Turn hat eine einzige Inspektionssteuerung mit provenienzgebundener Evidenz- und Claim-Inspektion, dazu Thread-Suche, inhabergebundene Pins, Export, Turn-Vergleich und explizite Follow-up-Eingrenzung. Antworten zitieren deterministisch nach MLA 9 mit erzeugtem Works Cited.
- **Research-Grounding ist strenger.** Nutzerintention hat Vorrang vor abgeleiteter Scope, expliziter Multi-Work-Scope wird eingehalten, gepinnte Evidenz bleibt in ihrem Preset, und der Generierungsvertrag — Ausforma, Evidenz-Marker, Nachvollziehbarkeit bei Unzulänglichkeit — wird vor der Akzeptanz einer Antwort validiert.
- **Generierung ist motorflexibel.** Ollama-nativ oder jeder OpenAI-kompatible Endpunkt (zum Beispiel ein lokaler Basalt-Server) kann die Generierung mit einer neutralen Reasoning-Effort-Einstellung steuern, während Embeddings bei Ollama bleiben — der Standard ist jetzt qwen3-embedding:0.6b, mit bge-m3 als kompatiblem Fallback.
- **Corpus Builder bricht sauber ab und kann headless laufen.** Kooperative Abbrüche erreichen jeden ungebundenen Build-Pass, das Document-Intelligence-Profil „none" wird eingehalten, Live-Fortschritt benennt den tatsächlich laufenden Pass, und die native Corpus-CLI erzeugt Reproduzierbarkeits-Manifeste aus eingefrorenen Pipeline-Bindungen.
- **Speicher- und Lebenszyklus-Härtung durchzieht die Anwendung.** Chroma-, Research- und Response-Library-Scans sind begrenzt und seitenweise, Job-Historien werden bedarfsgeladen, Single-Sync-Zulassung ist atomar, Abbruch ist race-frei, und ein zweigängiges Code-Audit korrigierte Korrektheits- und Provenienz-Defekte über alle Quellbereiche.
- **Das Frontend ist router-first und progressive geladen.** Router-owned Navigation deckt jeden Arbeitsraum ab, progressives Laden behält nutzbaren Inhalt bei Refreshes, State-Eigentum ist domain-scoped mit pro-Konto-Browser-Isolation, reaktive Invalidierung ersetzt DOM-Sweeps, und das Legacy-Runtime ist vollständig zurückgezogen.
- **Dokumentation und Audits schlossen den Zyklus ab.** Eine Dokumentationsprüfung korrigierte veraltete Verträge und erfasste die gelieferten Research-Anforderungen (PRD-RES-020…025), legacy DOM-Baselines wurden neu erzeugt, AGENTS.md wurde aktualisiert, und die README-Familie in 12 Sprachen wurde synchronisiert.

Der [User Guide](docs/USER_GUIDE.md) enthält die vollständige Funktionsreferenz.

## cELF-Traceability-Modell

DerridAIs wissenschaftliches Datenmodell folgt der cELF-Unterscheidung zwischen autoritativem dokumentarischem/wissenschaftlichem Zustand und rekonstruierbaren Rechenprojektionen. Bei vollständiger Nachverfolgbarkeit lautet der konzeptionelle Pfad:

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

Damit kann eine Antwort rückwärts von einem generierten Claim über Support, Evidenz, Record-Revision, SourceSpan und SourceDocument auditiert werden. Embeddings, Retrieval-Ränge, Reranker-Scores, Caches, UI-Zustand und andere operationsspezifische Werte bleiben abgeleiteter Zustand; sie werden nicht zu intrinsischen Eigenschaften des Quell-Records.

Siehe [SPECIFICATION.md](SPECIFICATION.md) für die normative cELF-1.0-Spezifikation.

## Architektur

DerridAIs top-level Abhängigkeits- und Autoritätsgrenzen sind:

```mermaid
flowchart LR
    Browser["web · Vue-3-Browser-App"]

    subgraph API["api · FastAPI"]
        REST["REST-Commands + Mutationen"]
        GQL["GraphQL-Lese-Fassade"]
        WS["WebSocket-Benachrichtigungen"]
        Reads["cELF-Lese-Services"]
        Domains["Corpus · Research · Pipelines · Jobs"]
    end

    Canonical["Kanonischer wissenschaftlicher Zustand<br/>Quellen · Records · Revisionen · Assertions · Evidenz"]
    System["Dauerhafter Serverzustand<br/>SQLite"]
    Chroma["Abgeleitete/rekonstruierbare Projektionen<br/>Chroma + Embeddings + Caches"]
    Providers["LLM-/Embedding-Provider"]
    NLP["Optionaler document-nlp-Worker"]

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

Für Entwickler, die innerhalb eines Subsystems arbeiten, sind die lokalen Karten spezifischer als diese Übersicht:

- [Backend-Anwendungskarte](api/app/README.md)
- [Backend-Testarchitektur](tests/README.md)
- [Berechnungspipelines](api/app/pipelines/README.md)
- [Frontend-Workspace](web/README.md)
- [Frontend-Anwendungskarte](web/src/README.md)
- [Frontend-Domänenschicht](web/src/domain/README.md)
- [Frontend-Komponenten](web/src/components/README.md)
- [Frontend-API-Clients](web/src/api/README.md)
- [Corpus-Builder-Frontend-Feature](web/src/features/corpus-builder/README.md)
- [Corpus-Builder-Komponenten](web/src/components/corpus-builder/README.md)
- [Pipeline-Studio-Komponenten](web/src/components/pipelines/README.md)
- [Frontend-Testarchitektur](web/tests/README.md)

### Beiträge nach Bereich

| Wenn Sie … ändern wollen                         | Starten Sie hier                                                                                                                                                                          |
| ------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Backend-/Domain-Verhalten                        | [`api/README.md`](api/README.md) → [`api/app/README.md`](api/app/README.md)                                                                                                               |
| Frontend-Route-/Workspace-Verhalten              | [`web/README.md`](web/README.md) → [`web/src/README.md`](web/src/README.md)                                                                                                               |
| Wiederverwendbare UI- oder Storybook-Komponenten | [`web/src/components/README.md`](web/src/components/README.md)                                                                                                                            |
| Corpus Builder                                   | [`web/src/features/corpus-builder/README.md`](web/src/features/corpus-builder/README.md) und [`web/src/components/corpus-builder/README.md`](web/src/components/corpus-builder/README.md) |
| Pipeline Studio                                  | [`api/app/pipelines/README.md`](api/app/pipelines/README.md) und [`web/src/components/pipelines/README.md`](web/src/components/pipelines/README.md)                                       |
| Tests / CI-Verantwortung                         | [`tests/README.md`](tests/README.md) und [`web/tests/README.md`](web/tests/README.md)                                                                                                     |

Lesen Sie vor einem Refactoring [`docs/CODE_READABILITY.md`](docs/CODE_READABILITY.md). Es hält Konventionen für Benennung, Dokumentation, Verschachtelung und Provenienzerhaltung fest, sowie die wichtigsten Fallstricke in Legacy-/abgeleitetem Zustandscode.

### Laufzeitdienste

- `web` — Vue 3, TypeScript, Pinia, Vue Router, Vite, PDF.js und nginx. Browseranwendung; proxyt `/api/` und nutzt REST, GraphQL sowie Realtime-Benachrichtigungen. Storybook ist ein optionales Dev-Profil.
- `api` — Python 3.12, FastAPI, Strawberry GraphQL, ChromaDB-Client, PyMuPDF, sentence-transformers und spaCy. Autoritative Anwendungsgrenze für Authentifizierung, Quellen/Korpus, cELF-Reads, Provenienz, RAG, Pipelines, Jobs und Systemzustand.
- `document-nlp` — optionaler isolierter BookNLP-Worker für englische Document Intelligence. Er erhält begrenzten, geprüften Text und besitzt keine Korpusautorität.
- `chroma` — optionaler HTTP-Chroma-Server. Der eingebettete `PersistentClient` bleibt Standard; beide Modi speichern abgeleitete Such-/Vektorprojektionen.
- `ollama` — optionaler lokaler Ollama-Dienst. DerridAI kann stattdessen bereits auf dem Host laufendes Ollama oder jeden konfigurierten OpenAI-kompatiblen Endpoint verwenden.

Der Standard-Compose-Stack startet `web` und `api`; die übrigen Dienste sind optionale Profile oder externe Provider.

### Autorität und Persistenz

DerridAI behandelt absichtlich nicht jeden Store als gleich autoritativ:

- **Kanonischer wissenschaftlicher Zustand** — Quellenassets/-identität, Records und Revisionen, Field Assertions, Reviewentscheidungen, exakte Evidenz-/Support-Bindungen und Veröffentlichungszustand.
- **Dauerhafter Serverzustand** — Authentifizierung sowie System-/Provenienz-/Job-/Pipeline-Zustand in SQLite unter `./data`.
- **Abgeleiteter/rekonstruierbarer Zustand** — Chroma-Indizes, Embeddings, Metadaten-Exemplarprojektionen, Retrieval-Scores, semantische Inhaltsprojektionen, Document-Intelligence-Ausgaben und Caches.
- **Browser-Workspace-Zustand** — lokale Präferenzen und ungespeicherter Workspace-Zustand, getrennt von Korpusautorität.

### Transportaufteilung

- **REST**: alle Commands und Mutationen, einschließlich Uploads, Reviewentscheidungen, Jobs, Veröffentlichung, Administration, Backup und Restore.
- **GraphQL**: read-only cELF-Query-Fassade unter `POST /api/graphql`; keine Mutation- oder Subscription-Root.
- **WebSocket**: authentifizierte Realtime-Benachrichtigungsebene unter `WS /api/ws/events`; niemals Source of Truth.

Details zu Modulverantwortung, Persistenzgrenzen und Datenfluss: [Architecture](docs/ARCHITECTURE.md), [GraphQL](docs/GRAPHQL.md) und [Realtime](docs/REALTIME.md).

## Erste Schritte

Dies sind die unterstützten Schritte für einen frischen Checkout.

### 1. Voraussetzungen

Installieren Sie Git, Docker Engine/Desktop mit `docker compose` und einen LLM-Endpoint. Standardmäßig wird Ollama auf dem Host erwartet.

Standardmodelle:

```text
gemma4:e2b
qwen3-embedding:0.6b
```

### 2. Klonen und konfigurieren

```bash
git clone https://github.com/ajschlosser/DerridAI.git
cd DerridAI
cp .env.example .env
```

PowerShell:

```powershell
Copy-Item .env.example .env
```

Unter Docker Desktop mit WSL setzen Sie `HOST_UID` und `HOST_GID` in `.env` auf die Ausgabe von `id -u` und `id -g`, damit bind-gemountete SQLite-/Chroma-Dateien Ihrem Host-Benutzer gehören.

Exportieren Sie DerridAI-Test-Storage-Variablen wie `CHROMA_DATA_ROOT`, `AUTH_DB_PATH`, `SYSTEM_DB_PATH` oder `CHROMA_PATH` nicht global in Ihrer Shell. Compose interpoliert exportierte Variablen, bevor die Werte aus der Datei in den Container übergeben werden.

### 3. Modelle bereitstellen

Für Ollama, das bereits auf dem Host läuft:

```bash
ollama pull gemma4:e2b
ollama pull qwen3-embedding:0.6b
```

Die Standard-`.env.example` verwendet:

```env
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL=gemma4:e2b
OLLAMA_EMBED_MODEL=qwen3-embedding:0.6b
EMBEDDING_PROVIDER=ollama
```

Oder den optionalen Compose-Ollama-Dienst verwenden:

```bash
docker compose --profile ollama up -d ollama
docker compose exec ollama ollama pull gemma4:e2b
docker compose exec ollama ollama pull qwen3-embedding:0.6b
```

Danach in `.env` setzen: `OLLAMA_BASE_URL=http://ollama:11434`.

Generierung (Chat) und Embeddings sind unabhängig. Ollama bleibt die Standard-Generierungs-Engine (`OLLAMA_MODEL`) und der Standard-Embedding-Provider (`OLLAMA_EMBED_MODEL`). Um stattdessen mit einem beliebigen OpenAI-kompatiblen Server zu generieren — zum Beispiel einem lokalen [Basalt](https://github.com/jesdga95/basalt)-Endpoint — setzen Sie `OPENAI_COMPAT_BASE_URL` und `OPENAI_COMPAT_MODEL` (die mitgelieferte `.env.example` dokumentiert den Standard für ein host-betriebenes Gateway) und wählen ein OpenAI-kompatibles Providerprofil, während die Embeddings bei Ollama bleiben. `LLM_REASONING_EFFORT=none` (der Standard) unterdrückt standardmäßig aktives Reasoning bei Engines, die standardmäßig denken, und hält strukturierte wissenschaftliche Ausgaben deterministisch und kostengünstig.

### 4. DerridAI starten

```bash
docker compose config --quiet
docker compose up -d --build
```

Standardendpunkte:

- Anwendung: <http://localhost:8181>
- API: <http://127.0.0.1:8000>
- OpenAPI-Dokumentation: <http://127.0.0.1:8000/docs>

Beim ersten Start erstellen Sie im Browser das initiale Administratorkonto. Es werden keine Standardzugangsdaten ausgeliefert.

### 5. Installation prüfen

```bash
docker compose ps
curl -fsS http://127.0.0.1:8000/api/live
```

Die Liveness-Antwort sollte `"ok": true`, die Anwendungsversion und, wenn verfügbar, den eingebauten Git-Commit enthalten.

Für eine erweiterte Diagnose:

```bash
./scripts/diagnose.sh
```

PowerShell:

```powershell
.\scripts\diagnose.ps1
```

### 6. Optionale Dienste

```bash
# Lokales Ollama
docker compose --profile ollama up -d ollama

# Chroma-HTTP-Server (anschließend CHROMA_MODE=http setzen)
docker compose --profile chroma up -d chroma

# Englische BookNLP-Erweiterung für Document Intelligence
docker compose --profile document-nlp up -d document-nlp

# Storybook-Entwicklungsoberfläche
docker compose --profile dev up storybook
```

Vor Aktivierung oder Installation von NLP-Sprachpaketen [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) lesen.

### 7. Stoppen oder neu bauen

```bash
docker compose down

# nach dem Pull neuer Änderungen
docker compose down
docker compose up -d --build
```

Falls ältere Releases root-eigene Dateien unter `data/` hinterlassen haben, führen Sie auf unterstützten Unix-Systemen `./scripts/fix-data-permissions.sh` aus.

## Entwickler-Setup

CI verwendet Python 3.12 und Node 22.

Backend/Test-Umgebung:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install -r api/requirements-dev.txt
```

Frontend-Umgebung:

```bash
cd web
npm ci --no-audit --no-fund
npx playwright install chromium
cd ..
```

Schnelle lokale Qualitätsprüfungen:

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

`npm run format:repo` aus `web/` formatiert alle von Prettier unterstützten Repository-Dateien. Generierte Legacy-DOM-Snapshot-HTML-Dateien sind absichtlich ausgeschlossen.

Für ein änderungsbewusstes lokales Gate führen Sie nach der Installation beider Umgebungen `scripts/preflight.sh` vom Repository-Root aus. Es wählt Prüfungen aus dem Diff aus und stellt sicher, dass der Branch nicht hinter `origin/master` liegt; die Browser-Suiten bleiben CI-eigen.

Für Browser-Coverage, Storybook, CI-Parität und Beitragsregeln siehe [CONTRIBUTING.md](CONTRIBUTING.md).

## Beitragsbereich wählen

Beginnen Sie mit der am schmalsten geschnittenen Architekturkarte für den Teil, den Sie ändern wollen. So vermeiden Sie, das gesamte Repository kennenlernen zu müssen, bevor Sie einen fokussierten Beitrag leisten.

| Änderungsbereich                      | Starten Sie hier                                                                                                                                                        | Wichtige Grenze / häufiger Fehler                                                                                                                                  |
| ------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Quellenaufnahme und Extraktion        | [Backend-Karte](api/app/README.md), [Aufnahme-Sicherheit](docs/INGESTION_VALIDATION.md)                                                                                 | Behandeln Sie jede Quelle als inerte, nicht vertrauenswürdige Daten; bewahren medienspezifische Locators und Extraktorprovenienz.                                  |
| Corpus Builder und Review             | [Backend-Anwendungskarte](api/app/README.md), [Frontend-Feature](web/src/features/corpus-builder/README.md), [Komponenten](web/src/components/corpus-builder/README.md) | `corpus_builder.py` und `PdfCorpusBuilder.vue` sind Orchestrierungs-/Kompatibilitäts-Owner, keine Standard-Heime für neue Domain-Logik.                            |
| Metadaten, Assertions und Evidenz     | [Metadatenschemata](docs/METADATA_SCHEMAS.md), [Metadata Memory](docs/METADATA_MEMORY.md), [Project Context](docs/PROJECT_CONTEXT.md)                                   | Halten Sie Herleitung, Evaluation, Autorität, Wertestatus, Revision und Evidenz getrennt; pressen Sie sie nicht zu einem einzigen Wert oder Flag zusammen.         |
| Research, Retrieval und Pipelines     | [Pipeline-Backend](api/app/pipelines/README.md), [Pipeline-UI](web/src/components/pipelines/README.md), [Architektur](docs/ARCHITECTURE.md)                             | Retrieval-Scores und Indizes sind abgeleiteter Zustand. Exakte Evidenz-/Support-Bindung ist deterministischer wissenschaftlicher Zustand.                          |
| REST, GraphQL oder Realtime           | [Backend-Karte](api/README.md), [Frontend-API-Clients](web/src/api/README.md), [GraphQL](docs/GRAPHQL.md), [Realtime](docs/REALTIME.md)                                 | REST besitzt Mutationen; GraphQL ist read-only; WebSocket-Nachrichten signalisieren Änderungen und müssen kanonische Reads folgen.                                 |
| Frontend-UI oder State                | [Frontend-Workspace](web/README.md), [Anwendungskarte](web/src/README.md), [Domänenschicht](web/src/domain/README.md)                                                   | Benutzersichtbare Strings in i18n halten, WCAG-Verhalten bewahren und keine neuen Abhängigkeiten vom verbleibenden Kompatibilitäts-Runtime schaffen.               |
| Statische Forschungswebsites / SDK    | [Frontend-Workspace](web/README.md), `web/site/`, `web/sdk/`, `api/app/site_publication.py`                                                                             | Generierte Dateien `api/app/site_assets/derridai-*.js` sind Build-Outputs; ändern Sie deren TypeScript-/Vue-Quellen und generieren Sie neu.                        |
| Tests und CI                          | [Backend-Tests](tests/README.md), [Frontend-Tests](web/tests/README.md), [Beitragen](CONTRIBUTING.md)                                                                   | Contract-Tests sind absichtlich vom breiten Backend-Lauf getrennt; Characterization-Snapshots ändern sich nur bei verstandenen Verhaltensänderungen.               |
| cELF/Spezifikation oder Anforderungen | [SPECIFICATION.md](SPECIFICATION.md), [Anforderungen](docs/requirements/README.md)                                                                                      | Bewahren Sie normative Anforderungs-Identifikatoren und Nachverfolgbarkeit; Implementierungsdetails dürfen die cELF-Semantik nicht stillschweigend neu definieren. |

## Repository-Übersicht

- `api/app/` — FastAPI-Backend: Quellen/Korpus, cELF-Read-Services, GraphQL, Realtime, Provenienz, Pipelines, RAG, Provider, Persistenz und Jobs.
- `web/src/` — Vue-3-Anwendung: Views, Komponenten, Pinia-Stores, Routing, API-Clients, Realtime-Client, Domainmodule und die schrumpfende, isolierte Legacy-Kompatibilitätsschicht.
- `web/sdk/` — framework-neutrales TypeScript-SDK für Publikations-Loading, lokales Retrieval, Zitate, Annotationen, Provider-Injection und Research.
- `web/site/` — Vue-Einstiegspunkt generierter Websites und Kompatibilitätsadapter für die Runtime der portablen Forschungswebsites.
- `booknlp-worker/` — optionaler isolierter BookNLP-Worker.
- `tests/` — Backend-, Regression-, Contract-, Release-Consistency- und Architekturtests.
- `web/tests/frontend/` — Vitest-Komponenten-/Domain-Tests.
- `web/tests/e2e/` — Playwright-, Storybook-, Accessibility- und Characterization-Coverage.
- `docs/` — aktuelle Architektur-/Domainverträge und historische Release Notes.
- `data/` — lokaler Laufzeitzustand; bis auf Platzhalter git-ignored. Inhalte niemals committen.

## Dokumentation

Beginnen Sie mit den Dokumenten, die das aktuelle Verhalten beschreiben:

- [User Guide](docs/USER_GUIDE.md) — Funktions- und Workflow-Referenz
- [Architecture](docs/ARCHITECTURE.md) — Laufzeitgrenzen, Autorität, Persistenz und Datenfluss
- [cELF-1.0-Spezifikation](SPECIFICATION.md) — normatives Informationsmodell und Konformitätsanforderungen
- [Project Context](docs/PROJECT_CONTEXT.md) — wissenschaftliche Begründung und implementierte/geplante Fähigkeiten
- [GraphQL](docs/GRAPHQL.md) — read-only cELF-Abfragefassade
- [Realtime](docs/REALTIME.md) — WebSocket-Benachrichtigungsprotokoll und Resynchronisierung
- [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) — abgeleitete linguistische Analyse und Sprachpakete
- [Source Ingestion](docs/INGESTION_VALIDATION.md) — Sicherheit, Limits und Extraktionstreue
- [Metadata Schemas](docs/METADATA_SCHEMAS.md) — konfigurierbare Feldverträge und Modellinstruktionen
- [Metadata Memory](docs/METADATA_MEMORY.md) — geprüfte Präzedenzfälle und Autoritätsgrenzen
- [FieldAssertion Migration](docs/FIELD_ASSERTION_MIGRATION.md) — kanonisches Assertion-Modell und Kompatibilitätsarbeit
- [Code-Lesbarkeit](docs/CODE_READABILITY.md) — Konventionen für Benennung, Dokumentation, komplexe Logik und Refactoring
- [CONTRIBUTING.md](CONTRIBUTING.md) und [AGENTS.md](AGENTS.md) — Entwicklungsregeln und Qualitäts-Gates

Releasehistorie: [CHANGELOG.md](CHANGELOG.md) und `docs/notes/<version>.md`. Versionsspezifische Release Notes sind historische Aufzeichnungen, keine Dokumente über aktuelle Architektur oder den Backlog.

## Lizenz

DerridAI steht unter der [GNU Affero General Public License v3.0](LICENSE).

Copyright © 2026 Aaron John Schlosser, PhD. Die Anwendung zeigt außerdem © 2026 The New England Transcendental Club of California.
