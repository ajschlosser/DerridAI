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

![DerridAI logó](https://repository-images.githubusercontent.com/1336867942/1ef2d928-ee57-480e-addb-5caf6acc1754)

[English](README.md) · [Français](README.fr.md) · [Español](README.es.md) · [Português](README.pt.md) · [Deutsch](README.de.md) · [Italiano](README.it.md) · [Magyar](README.hu.md) · [Русский](README.ru.md) · [हिन्दी](README.hi.md) · [বাংলা](README.bn.md) · [العربية](README.ar.md) · [简体中文](README.zh-CN.md)

A DerridAI helyi futtatásra épülő, provenienciát megőrző kutatási környezet tudományos korpuszok létrehozásához, ellenőrzéséhez, kereséséhez és lekérdezéséhez. Egyetlen Docker-alkalmazásban egyesíti a forrásbevitelt, az ember által felügyelt korpuszépítést, a bizonyítékhoz kötött metaadat-gazdagítást, a származtatott vektoros/keresési indexeket és a bizonyítékalapú retrieval-augmented generation (RAG) folyamatot.

A DerridAI egyben a **cELF 1.0 — Capta-Enriched Locatable Factum** eredeti referencia-implementációja, amely provenienciát megőrző információs architektúrát határoz meg MI-támogatott dokumentumkutatáshoz. A rendszer külön és ellenőrizhetően kezeli a forrásazonosságot, a rekordazonosságot és revíziót, a metaadat-állításokat, a bizonyítékot, a generált állításokat és a támogatási kapcsolatokat, ahelyett hogy mindezt egy átláthatatlan vektoradatbázisba lapítaná.

Aktuális verzió: **0.83.0 — Haverhill** ([kiadási jegyzetek](docs/notes/0.83.0.md)). Ez a README a Haverhill kiadást írja le.

## Mit tud a DerridAI?

- **Heterogén források beszerzése és betöltése.** PDF, egyszerű szöveg, RTF, DOCX, kép és hang feltöltése; URL-ek és Project Gutenberg-anyagok importálása; illetve Corpus Capture használata művek felfedezésére és beszerzésére Wikidata-, Project Gutenberg- és Wikisource-adaptereken keresztül. A betöltés médiumspecifikus biztonsági és erőforráskorlátokat alkalmaz, és megőrzi az extractor/eszköz/verzió provenienciáját.
- **Médiumhoz igazodó korpuszépítés.** A Corpus Builder elkülöníti a forrás regisztrációját, kinyerést/átírást, source-unit leképezést, struktúrát/szegmentálást, gazdagítást, rekordépítést, felülvizsgálatot és publikálást. A vezérlők és bizonyítékkoordináták a forrás médiumához igazodnak, nem erőltetnek PDF-/oldalfogalmakat mindenre. Ugyanez a workflow futtatható interfész nélkül (headless) is a natív corpus CLI-n, amely build-enként befagyasztja a pipeline-kötéseket és reprodukálhatósági manifestet ír.
- **cELF-proveniencia és mezőautorítás megőrzése.** A kanonikus `FieldAssertion` rekordok külön kezelik a származtatást, értékelést, autoritást, értékállapotot, konfidenciát, bizonyítékot, szereplőt/modellt, stabil mezőazonosságot és rekordrevíziót. Az emberi megerősítés nem törli a modell vagy determinisztikus eljárás eredeti provenienciáját.
- **Rekordok felülvizsgálata kontextusba helyezett bizonyítékokkal.** A reviewer szerkesztheti a szöveget és metaadatokat, megvizsgálhatja a `SourceSpan`-okat és más rekordok bizonyítékait, összehasonlíthat revíziókat, bejárhat szemantikus térképeket és kapcsolatokat, elfogadhat/elutasíthat javaslatokat, és auditálható döntésekkel publikálhat. Az optimista mentés reszponzívvá teszi a felületet, miközben azonos rekord ütköző írásai sorosítva futnak.
- **Konfigurálható metaadatsémák és ellenőrzött precedensek.** A sémák stabil mezőket, típusokat, kontrollált értékeket, bizonyíték-/review-szabályokat, POS/NER-tippeket, mezőhatókört, modellutasításokat és retrieval policy-t definiálnak. Az ellenőrzött példák korlátozott, bizonyítékhoz kötött precedensekké válhatnak a későbbi gazdagításhoz anélkül, hogy felülírnák a kanonikus reviewer-döntéseket.
- **Opcionális Document Intelligence.** Egy szolgáltatófüggetlen, származtatott elemzési réteg entitásokat, koreferenciát, idézetbeszélő-információkat és szemantikus tartalmi kapcsolatokat adhat. A kis angol és francia spaCy-modellek, valamint a LatinCy az akadémiai/classicus latinhoz vannak csomagolva; a többi digest-verifikált nyelvi csomagot az adminisztrátor kezeli, az izolált BookNLP worker pedig opcionális angol kiegészítés marad. Ezek az annotációk újraépíthető elemzések maradnak, nem forrásbizonyítékok és nem korpuszautorítás.
- **Keresés származtatott projekciókban a korpusz összekeverése nélkül.** A ChromaDB újraépíthető szemantikus/keresési projekciókat és cache-eket tárol embedded vagy HTTP-szerver módban. Elérhető dense, lexical és MMR retrieval, RRF, szűrés, nyelvi routing és korlátozott cross-encoder reranking.
- **Bizonyítékalapú Research/RAG.** A Research támogatja a hibrid retrievalt, rerankinget, kiválasztott bizonyíték módot, evidence budgeteket, opcionális, a Record méretére reagáló retrieval-méretezést, streamelt/megszakítható generálást, determinisztikus hivatkozás-renderelést, claim/support perzisztenciát, claim-validálást, response/claim memóriát és LLM-gradinget. A Research beszélgetések szálakba szerveződnek, körhöz kötött bizonyíték-inspekcióval, explicite határolt follow-upokkal és determinisztikus MLA 9 hivatkozásokkal. A hiányos provenienciájú rekordok kizáródnak a bizonyítékok közül ahelyett, hogy csendben érvényes supportként jelennének meg.
- **Hordozható kutatási webhelyek publikálása.** A Works publikálhatatlan változó statikus snapshotokat Works/Record-böngészéshez, metaadat-szűréshez, helyi annotációkhoz, kulcsszavas/szemantikus/hibrid kereséshez, böngészőre kész vektorokhoz vagy helyi Transformers.js indexeléshez, olvasó által konfigurált generációs providerekhez és bizonyítékalapú Research-hez. A generált válaszok determinisztikus inline hivatkozásai visszamutatnak a megfelelő bizonyítékra, és a publikált felület saját Vue entrypointtal rendelkezik a framework-független DerridAI SDK felett.
- **MI-pipeline-ok vizsgálata és konfigurálása.** A Pipeline Studio elkülöníti a szerver által kezelt workflow-célokat, stratégia-családokat és tudományos hatásokat; exponálja a típusos stage-bemeneteket/kimeneteket, a feloldott wiringet, a verziózott definíciókat és hozzárendeléseket, a trace-eket, a hatókör-/latency-/komplexitásmetrikákat, a retrieval hangoló portokat, a nem perzisztens összehasonlítást és a fix eset benchmarkokat. A retrieval-, memória-, metaadat-precedens-, reviewer-evidence-, recovery-, szegmentációs és enrichment szakaszok explicit módon konfigurálhatók, miközben a proveniencia-/autoritás-gate-ek strukturális korlátok maradnak.
- **API-transzportok elkülönítése felelősség szerint.** A REST kezeli a parancsokat és mutációkat; egy csak olvasható, cELF-tudatos GraphQL façade tipizált olvasásokat állít össze; egy hitelesített WebSocket-sík valós idejű műveleti értesítéseket küld. A realtime üzenetek soha nem kanonikus állapotok, a kliens REST/GraphQL alapján újraszinkronizálhat.
- **Kontrollált többfelhasználós kutatás.** A beépített Administrator és Researcher szerepköröket, valamint a kutatók számára biztonságos egyedi szerepköröket a UI és az API is kikényszeríti. A kutató számára látható forrásszöveg az API-határon összegzésre kerül, a jobok tulajdonoshoz kötöttek, az adminisztrátori korpusz-/rendszermódosítások pedig nem érhetők el.
- **A hosszú futású műveletek megfigyelhetők maradnak, és az oldalak használhatók, miközben az adatok változnak.** Korpuszépítés, LLM-review, RAG, grading, importok, modell-/nyelvi csomag műveletek és vektor-upsertek megszakítható műveletként jelennek meg tartós snapshot/history és realtime progress mellett. Az erőforrás-változás-értesítések kanonikus újabetöltést indítanak anélkül, hogy a WebSocket-állapot autoritatívvá válna, és a fokozatosan betöltött workspace-ek megtartják a hasznos tartalmat, elkülönítik a hibákat és eldobják az elavult válaszokat.
- **Akadálymentes, többnyelvű felület.** Az angol és kanadai francia elsődleges UI-lokálék, kikényszerített kulcsparitással; a README-k ennél több nyelvet fednek le. WCAG 2.2 AA, billentyűzetes kezelés, látható fókusz, reflow, reduced motion, forced colors/high contrast és hosszú szöveges/lokalizációs tesztek kiadási kritériumok. A Help Center keresés-első, szerepkör-tudatos, könyvjelzőzhető, és feladathoz kötött parancsikonokat, útvonal-vezérlési útmutatásokat, workflow-FAQ-kat, valamint technikai és közérthető fogalomtárat tartalmaz.
- **A kutatási környezet biztonsági mentése.** A backup/restore lefedi a workspace-eket, audit history-t, providerprofilokat, forrásasseteket, rendszer-/provenienciaállapotot és a Chroma-gyűjteményeket az embeddingekkel együtt.

## Az aktuális `master` állapota

Az alábbi összefoglaló a Haverhill kiadást írja le.

- **A Research szálak körül szerveződik.** Dátum szerint csoportosított, tartós szálak váltják fel az elszigetelt futásokat; minden körhöz egy inspektó vezérlő tartozik provenance-hez kötött bizonyíték- és claim-inspekcióval, valamint szálbeli keresés, tulajdonoshoz kötött kitűzők, export, kör-összehasonlítás és explicite follow-up-határolás. A válaszok determinisztikusan MLA 9 szerint hivatkoznak, generált Works Cited listával.
- **A Research grounding szigorúbb.** A felhasználói szándék elsőséget kap az inferált hatálylyal szemben, az explicite multi-mű hatályt tiszteletben tartja, a kitűzött bizonyíték a presetjében marad, és a generációs szerződés — kimeneti forma, bizonyíték-markerek, elégtelenség-traceabilitás — mielőtt a válasz elfogadtatna, validálva van.
- **A generálás motorfüggetlen.** Az Ollama-natív vagy bármely OpenAI-kompatibilis végpont (például egy helyi Basalt szerver) vezérelheti a generálást semleges reasoning-effort beállítással, miközben az embeddings az Ollama-n maradnak — mostantól alapértelmezetten qwen3-embedding:0.6b, bge-m3 kompatibilis tartalékként.
- **A Corpus Builder tisztán megszakítható és headless is futtatható.** A kooperatív megszakítás eléri minden korlátlan build-paszt, a Document Intelligence „none" profil tiszteletben tartott, az élő haladás a ténylegesen futó paszt nevezi meg, és a natív corpus CLI fagyasztott pipeline-kötésekből reprodukálhatósági manifesteket készíti.
- **A memória- és életciklus-hardening az egész alkalmazásra kiterjed.** A Chroma-, Research- és Response Library-szkennelések korlátosak és lapozottak, a job-előzmények igény szerint töltődnek, az egyszeri szinkron-admisszió atomi, a megszakítás versenytől mentes, és egy kétlépéses kódaudit javította a helyességi és provenance-hibákat minden forrásterületen.
- **A frontend router-first és progresszíven töltődik.** A router által kezelt navigáció minden munkaterületet lefed, a progresszív töltés használható tartalmat tart fenn refresh-ek alatt, az állapot-tulajdon domain-scope-olt, account-onkénti browser-elzigétellel, a reaktív invalidáció váltja fel a DOM-szkennelést, és a legacy runtime teljesen ki van vonva.
- **A dokumentáció és az auditok zárták le a kört.** Egy dokumentációs áttekintés kijavította az elavult szerződéseket és rögzítette a kiszállított Research-igényeket (PRD-RES-020…025), a legacy DOM-baseline-ok újra generálódtak, az AGENTS.md frissült, és a 12 nyelvű README-család szinkronizálva lett.

A teljes funkcióleírásért lásd a [Felhasználói útmutatót](docs/USER_GUIDE.md).

## cELF nyomonkövetési modell

A DerridAI tudományos adatmodellje a cELF megkülönböztetését követi az autoritatív dokumentáris/tudományos állapot és az újraépíthető számítási projekciók között. Teljes nyomonkövetés esetén a fogalmi lánc:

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

Így egy válasz visszafelé auditálható egy generált állítástól indulva a támogatásán, a bizonyítékán, a rekordrevízióján, a source span-jén keresztül egészen a source documentig. Az embedding, retrieval rank, reranker score, cache, UI-állapot és más műveletspecifikus érték származtatott állapot marad; nem válik a forrásrekord belső tulajdonságává.

A normatív cELF 1.0 specifikációt lásd a [SPECIFICATION.md](SPECIFICATION.md) fájlban.

## Architektúra

A DerridAI legfontosabb függőségi és autoritási határai a következők:

```mermaid
flowchart LR
    Browser["web · Vue 3 böngészős alkalmazás"]

    subgraph API["api · FastAPI"]
        REST["REST parancsok + mutációk"]
        GQL["GraphQL olvasási façade"]
        WS["WebSocket-értesítések"]
        Reads["cELF olvasási szolgáltatások"]
        Domains["Corpus · Research · Pipelines · Jobs"]
    end

    Canonical["Kanonikus tudományos állapot<br/>források · rekordok · revíziók · állítások · bizonyítékok"]
    System["Tartós szerverállapot<br/>SQLite"]
    Chroma["Származtatott/újraépíthető projekciók<br/>Chroma + embeddingek + cache-ek"]
    Providers["LLM / embedding providerek"]
    NLP["Opcionális document-nlp worker"]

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

Az alrendszereken belül dolgozó fejlesztők számára a helyi térképek konkrétabbak ennél az összefoglalónál:

- [Backend alkalmazástérkép](api/app/README.md)
- [Backend tesztarchitektúra](tests/README.md)
- [Számítási pipeline-ok](api/app/pipelines/README.md)
- [Frontend workspace](web/README.md)
- [Frontend alkalmazástérkép](web/src/README.md)
- [Frontend domain réteg](web/src/domain/README.md)
- [Frontend komponensek](web/src/components/README.md)
- [Frontend API kliensek](web/src/api/README.md)
- [Corpus Builder frontend feature](web/src/features/corpus-builder/README.md)
- [Corpus Builder komponensek](web/src/components/corpus-builder/README.md)
- [Pipeline Studio komponensek](web/src/components/pipelines/README.md)
- [Frontend tesztarchitektúra](web/tests/README.md)

### Hozzájárulás területenként

| Ha valamit meg akar változtatni…                 | Itt kezdje                                                                                                                                                                               |
| ------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Backend-/domain viselkedés                       | [`api/README.md`](api/README.md) → [`api/app/README.md`](api/app/README.md)                                                                                                              |
| Frontend route-/workspace viselkedés             | [`web/README.md`](web/README.md) → [`web/src/README.md`](web/src/README.md)                                                                                                              |
| Újrahasznosítható UI- vagy Storybook-komponensek | [`web/src/components/README.md`](web/src/components/README.md)                                                                                                                           |
| Corpus Builder                                   | [`web/src/features/corpus-builder/README.md`](web/src/features/corpus-builder/README.md) és [`web/src/components/corpus-builder/README.md`](web/src/components/corpus-builder/README.md) |
| Pipeline Studio                                  | [`api/app/pipelines/README.md`](api/app/pipelines/README.md) és [`web/src/components/pipelines/README.md`](web/src/components/pipelines/README.md)                                       |
| Tesztek / CI-ownership                           | [`tests/README.md`](tests/README.md) és [`web/tests/README.md`](web/tests/README.md)                                                                                                     |

Refactorálás előtt olvassa el a [`docs/CODE_READABILITY.md`](docs/CODE_READABILITY.md) fájlt. Tartalmazza az elnevezési, dokumentációs, beágyazási és proveniencia-megőrzési konvenciókat, valamint a legacy-/származtatott állapotú kód fő csapdáit.

### Futásidejű szolgáltatások

- `web` — Vue 3, TypeScript, Pinia, Vue Router, Vite, PDF.js és nginx. Böngészős alkalmazás; proxyzza az `/api/` útvonalat, és REST-et, GraphQL-t valamint realtime értesítéseket használ. A Storybook opcionális fejlesztői profil.
- `api` — Python 3.12, FastAPI, Strawberry GraphQL, ChromaDB kliens, PyMuPDF, sentence-transformers és spaCy. Autoritatív alkalmazási határ a hitelesítés, forrás/korpusz műveletek, cELF-olvasások, proveniencia, RAG, pipeline-ok, jobok és rendszerállapot számára.
- `document-nlp` — opcionális izolált BookNLP worker angol Document Intelligence céljára. Korlátozott, ellenőrzött szöveget kap, és nincs korpuszautorítása.
- `chroma` — opcionális HTTP Chroma szerver. Az embedded `PersistentClient` az alapértelmezés; mindkét mód származtatott keresési/vektorprojekciókat tárol.
- `ollama` — opcionális helyi Ollama szolgáltatás. A DerridAI használhat a hoston már futó Ollamát vagy bármely konfigurált OpenAI-kompatibilis endpointot.

Az alapértelmezett Compose stack a `web` és `api` szolgáltatást indítja; a többi opcionális profil vagy külső provider.

### Autoritás és perzisztencia

A DerridAI szándékosan nem kezel minden tárolót egyformán autoritatívként:

- **Kanonikus tudományos állapot** — forrásassetek/-azonosság, rekordok és revíziók, field assertionök, review-döntések, pontos evidence/support bindok és publikációs állapot.
- **Tartós szerverállapot** — hitelesítés és rendszer-/proveniencia-/job-/pipeline-állapot SQLite-ban a `./data` alatt.
- **Származtatott/újraépíthető állapot** — Chroma-indexek, embeddingek, metaadat-exemplar projekciók, retrieval score-ok, szemantikus tartalomprojekciók, Document Intelligence output és cache-ek.
- **Böngésző-workspace állapot** — helyi beállítások és nem mentett munka, külön a korpusz autoritásától.

### Transzportok szétválasztása

- **REST**: minden parancs és mutáció, többek között feltöltés, review-döntés, job, publikálás, adminisztráció, backup és restore.
- **GraphQL**: csak olvasható cELF-tudatos tipizált query façade a `POST /api/graphql` végponton; nincs Mutation vagy Subscription root.
- **WebSocket**: hitelesített realtime értesítési sík a `WS /api/ws/events` címen; soha nem source of truth.

Részletes modulfelelősség, perzisztenciahatárok és adatfolyam: [Architecture](docs/ARCHITECTURE.md), [GraphQL](docs/GRAPHQL.md), [Realtime](docs/REALTIME.md).

## Első lépések

Ezek a támogatott lépések egy tiszta repository-klónozáshoz.

### 1. Előfeltételek

Telepítse a Gitet, Docker Engine/Desktopot `docker compose` támogatással és egy LLM-endpointot. Az alapértelmezett konfiguráció a hoston futó Ollamát várja.

Alapértelmezett modellek:

```text
gemma4:e2b
qwen3-embedding:0.6b
```

### 2. Klónozás és konfigurálás

```bash
git clone https://github.com/ajschlosser/DerridAI.git
cd DerridAI
cp .env.example .env
```

PowerShell:

```powershell
Copy-Item .env.example .env
```

Docker Desktop + WSL esetén állítsa be a `HOST_UID` és `HOST_GID` értékét a `id -u`, illetve `id -g` kimenetére, hogy a bind-mountolt SQLite-/Chroma-fájlok a host felhasználójának tulajdonában maradjanak.

Ne exportálja globálisan a DerridAI teszt-storage változókat, például a `CHROMA_DATA_ROOT`, `AUTH_DB_PATH`, `SYSTEM_DB_PATH` vagy `CHROMA_PATH` értékeket a shellben; a Compose az exportált változókat interpolálja a fájlból származó értékek konténerbe kerülése előtt.

### 3. A konfigurált modellek előkészítése

Ha az Ollama már fut a hoston:

```bash
ollama pull gemma4:e2b
ollama pull qwen3-embedding:0.6b
```

Az alapértelmezett `.env.example` a következőket használja:

```env
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL=gemma4:e2b
OLLAMA_EMBED_MODEL=qwen3-embedding:0.6b
EMBEDDING_PROVIDER=ollama
```

Vagy használja az opcionális Compose Ollama szolgáltatást:

```bash
docker compose --profile ollama up -d ollama
docker compose exec ollama ollama pull gemma4:e2b
docker compose exec ollama ollama pull qwen3-embedding:0.6b
```

Eután állítsa be az `.env`-ben: `OLLAMA_BASE_URL=http://ollama:11434`.

A generáció (chat) és az embeddingek egymástól függetlenek. Az Ollama marad az alapértelmezett generációs motor (`OLLAMA_MODEL`) és az alapértelmezett embedding provider (`OLLAMA_EMBED_MODEL`). Ha helyette tetszőleges OpenAI-kompatibilis szerverrel szeretne generálni — például egy helyi [Basalt](https://github.com/jesdga95/basalt) endpointtal — állítsa be az `OPENAI_COMPAT_BASE_URL` és `OPENAI_COMPAT_MODEL` értékeit (a csomagolt `.env.example` dokumentálja a hoston futó gateway alapértelmezését), és válasszon OpenAI-kompatibilis provider profilt, miközben az embeddingek az Ollama-n maradnak. Az `LLM_REASONING_EFFORT=none` (az alapértelmezés) elnyomja az alapértelmezésben bekapcsolt reasoningot azokban a motorokban, amelyek alapértelmezésben gondolkodnak, és determinisztikus以及 olcsón tartják a strukturált tudományos kimeneteket.

### 4. DerridAI indítása

```bash
docker compose config --quiet
docker compose up -d --build
```

Alapértelmezett végpontok:

- Alkalmazás: <http://localhost:8181>
- API: <http://127.0.0.1:8000>
- OpenAPI dokumentáció: <http://127.0.0.1:8000/docs>

Első indításkor a böngészőben hozza létre a kezdeti adminisztrátori fiókot. Nincsenek csomagolt alapértelmezett hitelesítő adatok.

### 5. Telepítés ellenőrzése

```bash
docker compose ps
curl -fsS http://127.0.0.1:8000/api/live
```

A liveness válasznak tartalmaznia kell az `"ok": true` értéket, az alkalmazás verzióját és – ha elérhető – a buildbe ágyazott Git commitot.

Bővebb diagnosztika:

```bash
./scripts/diagnose.sh
```

PowerShell:

```powershell
.\scripts\diagnose.ps1
```

### 6. Opcionális szolgáltatások

```bash
# Helyi Ollama
docker compose --profile ollama up -d ollama

# Chroma HTTP szerver (utána CHROMA_MODE=http)
docker compose --profile chroma up -d chroma

# Angol BookNLP Document Intelligence kiegészítés
docker compose --profile document-nlp up -d document-nlp

# Storybook fejlesztői felület
docker compose --profile dev up storybook
```

NLP nyelvi csomagok engedélyezése vagy telepítése előtt olvassa el a [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) dokumentumot.

### 7. Leállítás vagy újraépítés

```bash
docker compose down

# frissítés után
docker compose down
docker compose up -d --build
```

Ha régi kiadás root tulajdonú fájlokat hagyott a `data/` alatt, futtassa a `./scripts/fix-data-permissions.sh` szkriptet támogatott Unix-szerű rendszeren.

## Fejlesztői környezet

A CI Python 3.12-t és Node 22-t használ.

Backend/teszt környezet:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install -r api/requirements-dev.txt
```

Frontend környezet:

```bash
cd web
npm ci --no-audit --no-fund
npx playwright install chromium
cd ..
```

Gyors helyi minőségkapuk:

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

A `web/` könyvtárból futtatott `npm run format:repo` minden Prettier által támogatott forrás-, konfigurációs és dokumentációs fájlt formáz. A generált legacy DOM snapshot HTML szándékosan kizárt.

A változás-érzékeny helyi gate-hez mindkét környezet telepítése után futtassa a `scripts/preflight.sh` szkriptet a repository gyökeréből. A diff alapján választja ki az ellenőrzéseket, és ellenőrzi, hogy a branch nincs-e lemaradva a `origin/master`-tól; a böngészős suite-ok a CI-é maradnak.

Böngészős lefedettséghez, Storybookhoz, CI-paritáshoz és hozzájárulási szabályokhoz lásd a [CONTRIBUTING.md](CONTRIBUTING.md) fájlt.

## Válasszon hozzájárulási területet

A tervezett változtatás részére a legszűkebb architektúra-térképpel kezdje. Így elkerülhető, hogy egy fókuszált hozzájárulás előtt meg kelljen tanulni az egész repository-t.

| Változási terület                    | Itt kezdje                                                                                                                                                               | Fontos határ / gyakori csapda                                                                                                                              |
| ------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Forrásbeszerzés és kinyerés          | [Backend-térkép](api/app/README.md), [beszerzési biztonság](docs/INGESTION_VALIDATION.md)                                                                                | Minden forrást inert, nem megbízható adatként kezeljen; őrizze meg a médiumspecifikus locatorokat és az extractor provenienciáját.                         |
| Corpus Builder és review             | [Backend alkalmazástérkép](api/app/README.md), [frontend feature](web/src/features/corpus-builder/README.md), [komponensek](web/src/components/corpus-builder/README.md) | A `corpus/corpus_builder.py` és a `PdfCorpusBuilder.vue` az orchestration/kompatibilitás felelősei, nem pedig az új domain logika alapértelmezett helyei.  |
| Metaadat, állítások és bizonyíték    | [Metaadatsémák](docs/METADATA_SCHEMAS.md), [Metadata Memory](docs/METADATA_MEMORY.md), [projektkontekstus](docs/PROJECT_CONTEXT.md)                                      | Tartsa külön a származtatást, az értékelést, az autoritást, az értékállapotot, a revíziót és a bizonyítékot; ne lapítsa őket egyetlen értéké vagy flaggé.  |
| Research, retrieval és pipeline-ok   | [Pipeline backend](api/app/pipelines/README.md), [Pipeline UI](web/src/components/pipelines/README.md), [architektúra](docs/ARCHITECTURE.md)                             | A retrieval score-ok és indexek származtatott állapot. A pontos evidence/support kötés determinisztikus tudományos állapot.                                |
| REST, GraphQL vagy realtime          | [Backend-térkép](api/README.md), [frontend API kliensek](web/src/api/README.md), [GraphQL](docs/GRAPHQL.md), [realtime](docs/REALTIME.md)                                | A REST birtokolja a mutációkat; a GraphQL csak olvasható; a WebSocket-üzenetek változást jelzés, és kanonikus olvasásokat kell követniük.                  |
| Frontend UI vagy state               | [Frontend workspace](web/README.md), [alkalmazástérkép](web/src/README.md), [domain réteg](web/src/domain/README.md)                                                     | Tartsa a felhasználónak szánt szövegeket i18n-ben, őrizze meg a WCAG-viselkedést, és kerülje el az új függőségeket a megmaradó kompatibilitási runtime-ra. |
| Statikus kutatási webhelyek / SDK    | [Frontend workspace](web/README.md), `web/site/`, `web/sdk/`, `api/app/site_publication.py`                                                                              | A generált `api/app/site_assets/derridai-*.js` fájlok build outputok; módosítsa a TypeScript-/Vue-forrásaikat és generálja újra őket.                      |
| Tesztek és CI                        | [Backend tesztek](tests/README.md), [frontend tesztek](web/tests/README.md), [hozzájárulás](CONTRIBUTING.md)                                                             | A contract tesztek szándékosan külön állnak a széles backend futástól; a characterization snapshotok csak megértett viselkedésváltozások esetén változnak. |
| cELF/specifikáció vagy követelmények | [SPECIFICATION.md](SPECIFICATION.md), [követelmények](docs/requirements/README.md)                                                                                       | Őrizze meg a normatív követelmény-azonosítókat és a nyomonkövethetőséget; az implementációs részletek nem írhatják újra csendben a cELF szemantikáját.     |

## Repository-térkép

- `api/app/` — FastAPI backend: forrás/korpusz, cELF read service-ek, GraphQL, realtime, proveniencia, pipeline-ok, RAG, providerek, perzisztencia és jobok.
- `web/src/` — Vue 3 alkalmazás: view-k, komponensek, Pinia store-ok, routing, API-kliensek, realtime kliens, domainmodulok és a zsugorodó, izolált legacy kompatibilitási réteg.
- `web/sdk/` — framework-független TypeScript SDK publikációk betöltéséhez, helyi retrievalhez, hivatkozásokhoz, annotációkhoz, provider-injectionhöz és Research-höz.
- `web/site/` — generált webhely Vue entrypointja és kompatibilitási adaptere a hordozható kutatási webhely runtime-hoz.
- `booknlp-worker/` — opcionális izolált BookNLP worker.
- `tests/` — backend, regresszió, contract, release-consistency és architektúratesztek.
- `web/tests/frontend/` — Vitest komponens-/domain tesztek.
- `web/tests/e2e/` — Playwright, Storybook, accessibility és characterization lefedettség.
- `docs/` — aktuális architektúra-/domain-szerződések és történeti kiadási jegyzetek.
- `data/` — helyi futásidejű állapot; a placeholder fájlok kivételével Git által ignorált. Tartalmát ne commitolja.

## Dokumentáció

Kezdje az aktuális viselkedést leíró dokumentumokkal:

- [Felhasználói útmutató](docs/USER_GUIDE.md) — funkció- és workflow-referencia
- [Architektúra](docs/ARCHITECTURE.md) — futásidejű határok, autoritás, perzisztencia és adatfolyam
- [cELF 1.0 specifikáció](SPECIFICATION.md) — normatív információs modell és megfelelőségi követelmények
- [Projektkontekstus](docs/PROJECT_CONTEXT.md) — tudományos indoklás és implementált/tervezett képességek
- [GraphQL](docs/GRAPHQL.md) — csak olvasható cELF query façade
- [Realtime](docs/REALTIME.md) — WebSocket-értesítési protokoll és reszinkronizáció
- [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) — származtatott nyelvészeti elemzés és nyelvi csomagok
- [Forrásbeszerzés](docs/INGESTION_VALIDATION.md) — biztonság, korlátok és kivonatolási hűség
- [Metaadatsémák](docs/METADATA_SCHEMAS.md) — konfigurálható mezőszerződések és modellutasítások
- [Metaadatmemória](docs/METADATA_MEMORY.md) — ellenőrzött precedensek és autoritáshatárok
- [FieldAssertion migráció](docs/FIELD_ASSERTION_MIGRATION.md) — kanonikus assertion-modell és kompatibilitási munka
- [Kódolvashatóság](docs/CODE_READABILITY.md) — elnevezési, dokumentációs, összetett logikai és refactorálási konvenciók
- [CONTRIBUTING.md](CONTRIBUTING.md) és [AGENTS.md](AGENTS.md) — fejlesztési szabályok és minőségkapuk

A kiadási előzmények a [CHANGELOG.md](CHANGELOG.md) és `docs/notes/<version>.md` alatt találhatók. A verzióspecifikus jegyzetek történeti dokumentumok, nem az aktuális architektúra vagy a backlog leírásai.

## Licenc

A DerridAI a [GNU Affero General Public License v3.0](LICENSE) alatt érhető el.

Copyright © 2026 Aaron John Schlosser, PhD. Az alkalmazás ezt is megjeleníti: © 2026 The New England Transcendental Club of California.
