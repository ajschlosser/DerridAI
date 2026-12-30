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

![Logo DerridAI](https://repository-images.githubusercontent.com/1336867942/1ef2d928-ee57-480e-addb-5caf6acc1754)

[English](README.md) · [Français](README.fr.md) · [Español](README.es.md) · [Português](README.pt.md) · [Deutsch](README.de.md) · [Italiano](README.it.md) · [Magyar](README.hu.md) · [Русский](README.ru.md) · [हिन्दी](README.hi.md) · [বাংলা](README.bn.md) · [العربية](README.ar.md) · [简体中文](README.zh-CN.md)

DerridAI è un ambiente di ricerca local-first che preserva la provenienza per costruire, revisionare, cercare e interrogare corpora accademici. Riunisce acquisizione delle fonti, costruzione del corpus con supervisione umana, arricchimento dei metadati legato alle evidenze, indici vettoriali/di ricerca derivati e retrieval-augmented generation (RAG) fondata sulle evidenze in un'unica applicazione Docker.

DerridAI è inoltre l'implementazione di riferimento originaria di **cELF 1.0 — Capta-Enriched Locatable Factum**, un'architettura informativa che preserva la provenienza per la ricerca documentaria assistita dall'IA. L'implementazione mantiene separatamente ispezionabili identità della fonte, identità e revisione del record, asserzioni di metadati, evidenze, claim generati e legami di supporto, invece di appiattirli in un unico archivio vettoriale opaco.

Versione corrente: **0.83.0 — Haverhill** ([note di rilascio](docs/notes/0.83.0.md)). Questo README descrive la release Haverhill.

## Cosa fa DerridAI

- **Acquisisce e importa fonti eterogenee.** Carica PDF, testo semplice, RTF, DOCX, immagini e audio; importa URL e materiale Project Gutenberg; oppure usa Corpus Capture per scoprire e acquisire opere tramite adattatori come Wikidata, Project Gutenberg e Wikisource. L'ingestione applica limiti di sicurezza/risorse specifici per il mezzo e conserva la provenienza di estrattore, strumento e versione.
- **Costruisce corpora con workflow sensibili al mezzo.** Corpus Builder separa registrazione della fonte, estrazione/trascrizione, mappatura delle unità di fonte, struttura/segmentazione, arricchimento, costruzione dei record, revisione e pubblicazione. Controlli e coordinate dell'evidenza si adattano al mezzo invece di applicare concetti PDF/pagina a tutto. Lo stesso workflow può essere eseguito in modalità headless tramite la CLI nativa del corpus, che congela i legami di pipeline per build e scrive un manifesto di riproducibilità.
- **Preserva provenienza cELF e autorità dei campi.** I `FieldAssertion` canonici distinguono derivazione, esito della valutazione, autorità, stato del valore, confidenza, evidenza, attore/modello, identità stabile del campo e revisione del record. La conferma umana non cancella la provenienza del modello o di una procedura deterministica.
- **Revisiona i record con l'evidenza nel contesto.** I revisori possono modificare testo e metadati, ispezionare `SourceSpan` ed evidenze provenienti da altri record, confrontare revisioni, esplorare mappe semantiche e relazioni, accettare/rifiutare suggerimenti e pubblicare decisioni auditabili. I salvataggi ottimistici mantengono l'interfaccia reattiva mentre le scritture conflittuali sullo stesso record vengono serializzate.
- **Usa schemi di metadati configurabili e precedenti revisionati.** Gli schemi definiscono campi stabili, tipi, valori controllati, regole di evidenza/revisione, suggerimenti POS/NER, ambito del campo, istruzioni al modello e policy di retrieval. Gli esempi revisionati diventano precedenti limitati e legati all'evidenza per arricchimenti successivi senza sostituire le decisioni canoniche del revisore.
- **Aggiunge Document Intelligence opzionale.** Un livello di analisi derivato e indipendente dal provider può aggiungere entità, coreferenza, informazioni sui parlanti delle citazioni e relazioni di contenuto semantico. Sono inclusi modelli spaCy piccoli per inglese e francese più LatinCy per il latino accademico/classico; altri language pack verificati tramite digest sono gestiti dall'amministratore, e un worker BookNLP isolato resta un potenziamento opzionale per l'inglese. Queste annotazioni restano analisi ricostruibili, non evidenza di fonte né autorità del corpus.
- **Cerca in proiezioni derivate senza confonderle con il corpus.** ChromaDB memorizza proiezioni semantiche/di ricerca e cache ricostruibili, in modalità embedded o server HTTP. Sono disponibili retrieval denso, lessicale e MMR, RRF, filtri, routing linguistico e reranking cross-encoder limitato dove appropriato.
- **Esegue Research/RAG fondato sulle evidenze.** Research supporta retrieval ibrido, reranking, modalità a evidenze selezionate, budget di evidenza, dimensionamento opzionale del retrieval consapevole della dimensione dei Record, generazione in streaming e annullabile, rendering deterministico delle citazioni, persistenza claim/support, validazione dei claim, memoria di risposte/claim e valutazione LLM. Le conversazioni Research sono organizzate in thread con ispezione delle evidenze legata al turno, delimitazione esplicita dei follow-up e citazioni MLA 9 deterministiche. I record con provenienza incompleta vengono esclusi dall'evidenza invece di essere trattati silenziosamente come supporto valido.
- **Pubblica siti di ricerca portabili.** Works può esportare snapshot statici immutabili con navigazione Works/Record, filtri sui metadati, annotazioni locali, ricerca per parole chiave/semantica/ibrida, vettori pronti per il browser o indicizzazione locale con Transformers.js, provider di generazione configurati dal lettore e Research fondato sulle evidenze. Le risposte generate legano citazioni inline deterministiche alle evidenze corrispondenti, e l'interfaccia pubblicata ha il proprio entrypoint Vue sopra l'SDK DerridAI indipendente dal framework.
- **Ispeziona e configura pipeline IA.** Pipeline Studio separa scopo del workflow, famiglia di strategie ed effetto accademico posseduti dal server; espone ingressi/uscite tipizzati degli stage, wiring risolto, definizioni e assegnazioni versionate, trace, metriche di ambito/latenza/complessità, porte di tuning del retrieval, confronti non persistenti e benchmark a casi fissi. Le fasi di retrieval, memoria, precedenti di metadati, evidenza del revisore, recovery, segmentazione ed enrichment possono diventare esplicite, mentre i gate di provenienza/autorità restano vincoli strutturali.
- **Separa i trasporti API per responsabilità.** REST gestisce comandi e mutazioni; una facciata GraphQL cELF di sola lettura compone query tipizzate; un piano WebSocket autenticato invia notifiche realtime sulle operazioni. I messaggi realtime non sono mai stato canonico e i client possono risincronizzarsi da REST/GraphQL.
- **Supporta ricerca multiutente controllata.** I ruoli integrati Administrator e Researcher, insieme a ruoli personalizzati sicuri per i ricercatori, sono applicati sia dall'UI sia dall'API. Il testo di fonte visibile al ricercatore viene sintetizzato al confine API, i job sono associati al proprietario e le mutazioni corpus/sistema riservate agli amministratori restano inaccessibili.
- **Mantiene osservabili le operazioni lunghe e le pagine utilizzabili mentre i dati cambiano.** Build del corpus, revisione LLM, RAG, grading, import, lavoro su modelli/language pack e upsert vettoriali appaiono come operazioni annullabili con snapshot/storico durevoli e progresso realtime. Le notifiche di variazione delle risorse innescano refetch canonici senza rendere autoritativo lo stato WebSocket, e i workspace caricati progressivamente mantengono contenuti utili, isolano gli errori e scartano risposte obsolete.
- **Fornisce un'interfaccia accessibile e multilingue.** Inglese e francese canadese sono locale di prima classe con parità delle chiavi verificata; la copertura README è più ampia. WCAG 2.2 AA, tastiera, focus visibile, reflow, movimento ridotto, forced colors/high contrast e test di localizzazione/stringhe lunghe sono criteri di rilascio. L'Help Center è orientato alla ricerca, sensibile ai ruoli, bookmarkabile e include scorciatoie operative, indicazioni di percorso, FAQ di workflow e un glossario tecnico/in linguaggio semplice.
- **Esegue backup dell'ambiente di ricerca.** Backup/restore copre workspace, cronologia di audit, profili provider, asset sorgente, stato sistema/provenienza e collezioni Chroma con gli embedding.

## Stato corrente di `master`

Il riepilogo seguente descrive la release Haverhill.

- **Research è uno spazio di thread.** Thread persistenti raggruppati per data sostituiscono le esecuzioni isolate; ogni turno ha un singolo controllo di ispezione con evidenze e claim legati alla provenienza, più ricerca nel thread, pin del proprietario, export, confronto dei turni e delimitazione esplicita dei follow-up. Le risposte citano in modo deterministico in MLA 9 con un Works Cited generato.
- **L'ancoraggio di Research è più rigoroso.** L'intento dell'utente prevale sull'ambito inferito, l'ambito esplicito multi-opera è rispettato, l'evidenza fissata resta nel suo preset, e il contratto di generazione — forma di uscita, marcatori di evidenza, tracciabilità delle insufficienze — è validato prima di accettare una risposta.
- **La generazione è flessibile quanto a motore.** Ollama nativo o qualsiasi endpoint compatibile con OpenAI (per esempio un server Basalt locale) può guidare la generazione con un'impostazione neutra di sforzo di ragionamento, mentre gli embeddings restano su Ollama — ora qwen3-embedding:0.6b come predefinito, con bge-m3 come alternativa compatibile.
- **Corpus Builder annulla in modo pulito e può funzionare in headless.** L'annullamento cooperativo raggiunge ogni passata di build non limitata, il profilo Document Intelligence « none » è rispettato, il progresso in tempo reale nomina la passata realmente in esecuzione, e la CLI nativa del corpus produce manifesti di riproducibilità da legami di pipeline congelati.
- **Il consolidamento di memoria e ciclo di vita attraversa l'applicazione.** Le scansioni di Chroma, Research e Response Library sono limitate e paginate, le storie dei job sono caricate su richiesta, l'ammissione di sincronizzazione singola è atomica, l'annullamento è privo di condizioni di gara, e un'audit del codice in due passate ha corretto difetti di correttezza e provenienza in tutte le aree sorgente.
- **Il frontend è router-first e caricato progressivamente.** La navigazione gestita dal router copre ogni spazio di lavoro, il caricamento progressivo mantiene contenuto utilizzabile durante i refresh, la proprietà dello stato è delimitata al dominio con isolamento del browser per account, l'invalidazione reattiva sostituisce le scansioni DOM, e il runtime legacy è completamente ritirato.
- **La documentazione e le audit hanno chiuso il ciclo.** Una revisione documentale ha corretto contratti obsoleti e registrato i requisiti Research consegnati (PRD-RES-020…025), le baseline DOM legacy sono state rigenerate, AGENTS.md è stato aggiornato e la famiglia di README in 12 lingue è stata sincronizzata.

Consultare la [Guida utente](docs/USER_GUIDE.md) per il riferimento completo delle funzionalità.

## Modello di tracciabilità cELF

Il modello dei dati accademici di DerridAI segue la distinzione cELF tra stato documentario/accademico autoritativo e proiezioni computazionali ricostruibili. Con tracciabilità completa, il percorso concettuale è:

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

In questo modo una risposta può essere auditata all'indietro da un claim generato fino al suo supporto, evidenza, revisione del record, segmento di fonte e documento sorgente. Embedding, rank di retrieval, score di reranking, cache, stato UI e altri valori specifici dell'operazione restano stato derivato; non diventano proprietà intrinseche del record sorgente.

Vedere [SPECIFICATION.md](SPECIFICATION.md) per la specifica normativa cELF 1.0.

## Architettura

I confini di dipendenza e autorità di primo livello di DerridAI sono:

```mermaid
flowchart LR
    Browser["web · app Vue 3 nel browser"]

    subgraph API["api · FastAPI"]
        REST["comandi REST + mutazioni"]
        GQL["facciata GraphQL di lettura"]
        WS["notifiche WebSocket"]
        Reads["servizi di lettura cELF"]
        Domains["Corpus · Research · Pipelines · Jobs"]
    end

    Canonical["Stato accademico canonico<br/>fonti · record · revisioni · asserzioni · evidenze"]
    System["Stato durevole del server<br/>SQLite"]
    Chroma["Proiezioni derivabili/ricostruibili<br/>Chroma + embedding + cache"]
    Providers["Provider LLM / embedding"]
    NLP["Worker document-nlp opzionale"]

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

Per chi sviluppa all'interno di un sottosistema, le mappe locali sono più specifiche di questa panoramica:

- [Mappa dell'applicazione backend](api/app/README.md)
- [Architettura dei test backend](tests/README.md)
- [Pipeline computationali](api/app/pipelines/README.md)
- [Workspace frontend](web/README.md)
- [Mappa dell'applicazione frontend](web/src/README.md)
- [Livello di dominio frontend](web/src/domain/README.md)
- [Componenti frontend](web/src/components/README.md)
- [Client API frontend](web/src/api/README.md)
- [Feature frontend di Corpus Builder](web/src/features/corpus-builder/README.md)
- [Componenti di Corpus Builder](web/src/components/corpus-builder/README.md)
- [Componenti di Pipeline Studio](web/src/components/pipelines/README.md)
- [Architettura dei test frontend](web/tests/README.md)

### Contribuire per area

| Se si vuole cambiare…                    | Inizia da qui                                                                                                                                                                           |
| ---------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Comportamento backend/dominio            | [`api/README.md`](api/README.md) → [`api/app/README.md`](api/app/README.md)                                                                                                             |
| Comportamento route/workspace frontend   | [`web/README.md`](web/README.md) → [`web/src/README.md`](web/src/README.md)                                                                                                             |
| Componenti UI o Storybook riutilizzabili | [`web/src/components/README.md`](web/src/components/README.md)                                                                                                                          |
| Corpus Builder                           | [`web/src/features/corpus-builder/README.md`](web/src/features/corpus-builder/README.md) e [`web/src/components/corpus-builder/README.md`](web/src/components/corpus-builder/README.md) |
| Pipeline Studio                          | [`api/app/pipelines/README.md`](api/app/pipelines/README.md) e [`web/src/components/pipelines/README.md`](web/src/components/pipelines/README.md)                                       |
| Proprietà di test / CI                   | [`tests/README.md`](tests/README.md) e [`web/tests/README.md`](web/tests/README.md)                                                                                                     |

Prima di un refactoring leggere [`docs/CODE_READABILITY.md`](docs/CODE_READABILITY.md). Registra le convenzioni di denominazione, documentazione, nidificazione e conservazione della provenienza, oltre alle principali trappole nel codice legacy/di stato derivato.

### Servizi runtime

- `web` — Vue 3, TypeScript, Pinia, Vue Router, Vite, PDF.js e nginx. È l'applicazione browser; fa da proxy a `/api/` e usa REST, GraphQL e notifiche realtime. Storybook è un profilo di sviluppo opzionale.
- `api` — Python 3.12, FastAPI, Strawberry GraphQL, client ChromaDB, PyMuPDF, sentence-transformers e spaCy. È il confine applicativo autoritativo per autenticazione, fonti/corpus, letture cELF, provenienza, RAG, pipeline, job e stato di sistema.
- `document-nlp` — worker BookNLP opzionale e isolato per Document Intelligence in inglese. Riceve testo revisionato e limitato e non ha autorità sul corpus.
- `chroma` — server HTTP Chroma opzionale. `PersistentClient` embedded resta il default; entrambe le modalità memorizzano proiezioni di ricerca/vettoriali derivate.
- `ollama` — servizio Ollama locale opzionale. DerridAI può usare in alternativa Ollama già in esecuzione sull'host o qualunque endpoint compatibile OpenAI configurato.

Lo stack Compose predefinito avvia `web` e `api`; gli altri servizi sono profili opzionali o provider esterni.

### Autorità e persistenza

DerridAI non considera intenzionalmente tutti gli store come ugualmente autoritativi:

- **Stato accademico canonico** — asset/identità delle fonti, record e revisioni, field assertion, decisioni di revisione, legami esatti di evidenza/supporto e stato di pubblicazione.
- **Stato durevole del server** — autenticazione e stato sistema/provenienza/job/pipeline in SQLite sotto `./data`.
- **Stato derivato/ricostruibile** — indici Chroma, embedding, proiezioni di esempi di metadati, score di retrieval, proiezioni di contenuto semantico, output Document Intelligence e cache.
- **Stato workspace del browser** — preferenze locali e lavoro non salvato, separati dall'autorità del corpus.

### Separazione dei trasporti

- **REST**: tutti i comandi e le mutazioni, inclusi upload, decisioni di revisione, job, pubblicazione, amministrazione, backup e restore.
- **GraphQL**: facciata tipizzata cELF di sola lettura a `POST /api/graphql`; nessuna radice Mutation o Subscription.
- **WebSocket**: piano autenticato di notifiche a `WS /api/ws/events`; mai fonte di verità.

Per ownership dei moduli, confini di persistenza e flusso dati vedere [Architecture](docs/ARCHITECTURE.md), [GraphQL](docs/GRAPHQL.md) e [Realtime](docs/REALTIME.md).

## Per iniziare

Questi sono i passi supportati per un checkout pulito.

### 1. Prerequisiti

Installare Git, Docker Engine/Desktop con `docker compose` e un endpoint LLM. La configurazione predefinita si aspetta Ollama sull'host.

Modelli predefiniti:

```text
gemma4:e2b
qwen3-embedding:0.6b
```

### 2. Clonare e configurare

```bash
git clone https://github.com/ajschlosser/DerridAI.git
cd DerridAI
cp .env.example .env
```

PowerShell:

```powershell
Copy-Item .env.example .env
```

Con Docker Desktop su WSL, impostare `HOST_UID` e `HOST_GID` in `.env` usando l'output di `id -u` e `id -g`, affinché i file SQLite/Chroma montati tramite bind continuino ad appartenere all'utente host.

Non esportare globalmente nella shell variabili di storage di test di DerridAI come `CHROMA_DATA_ROOT`, `AUTH_DB_PATH`, `SYSTEM_DB_PATH` o `CHROMA_PATH`. Compose interpola le variabili esportate prima che i valori del file vengano passati nel contenitore.

### 3. Preparare i modelli configurati

Con Ollama già in esecuzione sull'host:

```bash
ollama pull gemma4:e2b
ollama pull qwen3-embedding:0.6b
```

Il `.env.example` predefinito usa:

```env
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL=gemma4:e2b
OLLAMA_EMBED_MODEL=qwen3-embedding:0.6b
EMBEDDING_PROVIDER=ollama
```

Oppure usare il servizio Compose Ollama opzionale:

```bash
docker compose --profile ollama up -d ollama
docker compose exec ollama ollama pull gemma4:e2b
docker compose exec ollama ollama pull qwen3-embedding:0.6b
```

Poi impostare `OLLAMA_BASE_URL=http://ollama:11434` in `.env`.

La generazione (chat) e gli embedding sono indipendenti. Ollama resta il motore di generazione predefinito (`OLLAMA_MODEL`) e il provider di embedding predefinito (`OLLAMA_EMBED_MODEL`). Per generare invece con qualunque server compatibile OpenAI — per esempio un endpoint [Basalt](https://github.com/jesdga95/basalt) locale — impostare `OPENAI_COMPAT_BASE_URL` e `OPENAI_COMPAT_MODEL` (il `.env.example` incluso documenta il valore predefinito del gateway eseguito sull'host) e selezionare un profilo provider compatibile OpenAI, mentre gli embedding restano su Ollama. `LLM_REASONING_EFFORT=none` (il predefinito) sopprime il reasoning attivo per impostazione predefinita nei motori che ragionano per impostazione predefinita, mantenendo deterministici e economici l'output accademico strutturato.

### 4. Avviare DerridAI

```bash
docker compose config --quiet
docker compose up -d --build
```

Endpoint predefiniti:

- Applicazione: <http://localhost:8181>
- API: <http://127.0.0.1:8000>
- Documentazione OpenAPI: <http://127.0.0.1:8000/docs>

Al primo avvio, creare nel browser l'account amministratore iniziale. Non vengono fornite credenziali predefinite.

### 5. Verificare l'installazione

```bash
docker compose ps
curl -fsS http://127.0.0.1:8000/api/live
```

La risposta di liveness dovrebbe contenere `"ok": true`, la versione dell'applicazione e, se disponibile, il commit Git integrato.

Per una diagnostica più ampia:

```bash
./scripts/diagnose.sh
```

PowerShell:

```powershell
.\scripts\diagnose.ps1
```

### 6. Servizi opzionali

```bash
# Ollama locale
docker compose --profile ollama up -d ollama

# Server HTTP Chroma (poi impostare CHROMA_MODE=http)
docker compose --profile chroma up -d chroma

# Estensione inglese BookNLP per Document Intelligence
docker compose --profile document-nlp up -d document-nlp

# Superficie di sviluppo Storybook
docker compose --profile dev up storybook
```

Consultare [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) prima di abilitare o installare language pack NLP.

### 7. Arrestare o ricostruire

```bash
docker compose down

# dopo aver aggiornato il repository
docker compose down
docker compose up -d --build
```

Se una release precedente ha lasciato file di proprietà root sotto `data/`, eseguire `./scripts/fix-data-permissions.sh` su sistemi Unix-like supportati.

## Sviluppo

La CI usa Python 3.12 e Node 22.

Ambiente backend/test:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install -r api/requirements-dev.txt
```

Ambiente frontend:

```bash
cd web
npm ci --no-audit --no-fund
npx playwright install chromium
cd ..
```

Controlli locali rapidi:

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

Usare `npm run format:repo` da `web/` per formattare tutti i file supportati da Prettier. Gli snapshot HTML DOM legacy generati sono volutamente esclusi.

Per un gate locale consapevole delle modifiche, eseguire `scripts/preflight.sh` dalla radice del repository dopo aver installato entrambi gli ambienti. Seleziona i controlli in base al diff e verifica che il branch non sia indietro rispetto a `origin/master`; le suite browser restano di proprietà della CI.

Per copertura browser, Storybook, parità CI e regole di contribuzione vedere [CONTRIBUTING.md](CONTRIBUTING.md).

## Scegliere un'area di contribuzione

Iniziare con la mappa architetturale più ristretta per la parte che si intende modificare. Si evita così di dover conoscere l'intero repository prima di un contribuzione mirata.

| Area di modifica                     | Inizia da qui                                                                                                                                                                  | Confine importante / trappola comune                                                                                                                                |
| ------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Ingestione ed estrazione delle fonti | [Mappa backend](api/app/README.md), [sicurezza dell'ingestione](docs/INGESTION_VALIDATION.md)                                                                                  | Trattare ogni fonte come dati inerti e non attendibili; conservare locator specifici del mezzo e la provenienza dell'estrattore.                                    |
| Corpus Builder e revisione           | [Mappa dell'applicazione backend](api/app/README.md), [feature frontend](web/src/features/corpus-builder/README.md), [componenti](web/src/components/corpus-builder/README.md) | `corpus/corpus_builder.py` e `PdfCorpusBuilder.vue` sono responsabili dell'orchestrazione/della compatibilità, non le sedi predefinite per nuova logica di dominio. |
| Metadati, asserzioni ed evidenze     | [Schemi di metadati](docs/METADATA_SCHEMAS.md), [Metadata Memory](docs/METADATA_MEMORY.md), [contesto del progetto](docs/PROJECT_CONTEXT.md)                                   | Tenere distinti derivazione, valutazione, autorità, stato del valore, revisione ed evidenza; non appiattirli in un singolo valore o flag.                           |
| Research, retrieval e pipeline       | [Pipeline backend](api/app/pipelines/README.md), [Pipeline UI](web/src/components/pipelines/README.md), [architettura](docs/ARCHITECTURE.md)                                   | Score e indici di retrieval sono stato derivato. Il legame esatto evidenza/supporto è stato accademico deterministico.                                              |
| REST, GraphQL o realtime             | [Mappa backend](api/README.md), [client API frontend](web/src/api/README.md), [GraphQL](docs/GRAPHQL.md), [realtime](docs/REALTIME.md)                                         | REST possiede le mutazioni; GraphQL è di sola lettura; i messaggi WebSocket segnalano i cambiamenti e devono essere seguiti da letture canoniche.                   |
| UI frontend o stato                  | [Workspace frontend](web/README.md), [mappa dell'applicazione](web/src/README.md), [livello di dominio](web/src/domain/README.md)                                              | Mantenere le stringhe visibili all'utente in i18n, preservare il comportamento WCAG ed evitare nuove dipendenze dal runtime di compatibilità restante.              |
| Siti di ricerca statici / SDK        | [Workspace frontend](web/README.md), `web/site/`, `web/sdk/`, `api/app/site_publication.py`                                                                                    | I file generati `api/app/site_assets/derridai-*.js` sono output di build; modificare le relative sorgenti TypeScript/Vue e rigenerare.                              |
| Test e CI                            | [Test backend](tests/README.md), [test frontend](web/tests/README.md), [contributing](CONTRIBUTING.md)                                                                         | I contract test sono volutamente separati dall'esecuzione backend ampia; gli snapshot di caratterizzazione cambiano solo per cambiamenti di comportamento compresi. |
| cELF/specifica o requisiti           | [SPECIFICATION.md](SPECIFICATION.md), [requisiti](docs/requirements/README.md)                                                                                                 | Preservare identificatori di requisiti normativi e tracciabilità; i dettagli di implementazione non devono ridefinire silenziosamente la semantica cELF.            |

## Mappa del repository

- `api/app/` — backend FastAPI: fonti/corpus, servizi di lettura cELF, GraphQL, realtime, provenienza, pipeline, RAG, provider, persistenza e job.
- `web/src/` — applicazione Vue 3: view, componenti, store Pinia, routing, client API, client realtime, moduli di dominio e lo strato di compatibilità legacy isolato in riduzione.
- `web/sdk/` — SDK TypeScript indipendente dal framework per il caricamento delle pubblicazioni, il retrieval locale, le citazioni, le annotazioni, l'iniezione dei provider e Research.
- `web/site/` — entrypoint Vue del sito generato e adapter di compatibilità per il runtime del sito di ricerca portabile.
- `booknlp-worker/` — worker BookNLP opzionale e isolato.
- `tests/` — test backend, regressione, contract, consistenza release e architettura.
- `web/tests/frontend/` — test Vitest per componenti/dominio.
- `web/tests/e2e/` — Playwright, Storybook, accessibilità e caratterizzazione.
- `docs/` — contratti correnti di architettura/dominio e note di rilascio storiche.
- `data/` — stato runtime locale; ignorato da Git salvo placeholder. Non commetterne mai il contenuto.

## Documentazione

Iniziare con i documenti che descrivono il comportamento corrente:

- [Guida utente](docs/USER_GUIDE.md) — riferimento a funzioni e workflow
- [Architettura](docs/ARCHITECTURE.md) — confini runtime, autorità, persistenza e flusso dati
- [Specifica cELF 1.0](SPECIFICATION.md) — modello normativo e requisiti di conformità
- [Contesto del progetto](docs/PROJECT_CONTEXT.md) — motivazione accademica e capacità implementate/previste
- [GraphQL](docs/GRAPHQL.md) — facciata di query cELF di sola lettura
- [Realtime](docs/REALTIME.md) — protocollo di notifica WebSocket e risincronizzazione
- [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) — analisi linguistica derivata e language pack
- [Ingestione delle fonti](docs/INGESTION_VALIDATION.md) — sicurezza, limiti e fedeltà di estrazione
- [Schemi di metadati](docs/METADATA_SCHEMAS.md) — contratti di campo configurabili e istruzioni per il modello
- [Memoria dei metadati](docs/METADATA_MEMORY.md) — precedenti revisionati e confini di autorità
- [Migrazione FieldAssertion](docs/FIELD_ASSERTION_MIGRATION.md) — modello canonico delle asserzioni e lavoro di compatibilità
- [Leggibilità del codice](docs/CODE_READABILITY.md) — convenzioni di denominazione, documentazione, logica complessa e refactoring
- [CONTRIBUTING.md](CONTRIBUTING.md) e [AGENTS.md](AGENTS.md) — regole di sviluppo e quality gate

La cronologia dei rilasci è in [CHANGELOG.md](CHANGELOG.md) e `docs/notes/<version>.md`. Le note di versione sono documenti storici, non descrizioni dell'architettura corrente o del backlog.

## Licenza

DerridAI è distribuito secondo la [GNU Affero General Public License v3.0](LICENSE).

Copyright © 2026 Aaron John Schlosser, PhD. L'applicazione mostra anche © 2026 The New England Transcendental Club of California.
