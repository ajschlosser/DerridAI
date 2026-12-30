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

DerridAI est un environnement de recherche axé sur l’exécution locale et la préservation de la provenance, conçu pour créer, réviser, rechercher et interroger des corpus savants. Il réunit l’ingestion de sources, la construction de corpus avec validation humaine, l’enrichissement de métadonnées lié aux preuves, des index de recherche/vectoriels dérivés et une génération augmentée par récupération (RAG) fondée sur les preuves dans une seule application Docker.

DerridAI est aussi l’implémentation de référence d’origine de **cELF 1.0 — Capta-Enriched Locatable Factum**, une architecture d’information qui préserve la provenance pour la recherche documentaire assistée par IA. L’implémentation maintient séparément l’identité des sources, l’identité et les révisions des notices, les assertions de métadonnées, les preuves, les affirmations générées et leurs liens de support, plutôt que de les aplatir dans une base vectorielle opaque.

Version actuelle : **0.83.0 — Haverhill** ([notes de version](docs/notes/0.83.0.md)). Ce README décrit la version Haverhill.

## Ce que fait DerridAI

- **Acquisition et ingestion de sources hétérogènes.** Importez PDF, texte brut, RTF, DOCX, images et audio; importez des URL et du contenu Project Gutenberg; ou utilisez Corpus Capture pour découvrir et acquérir des œuvres via des adaptateurs tels que Wikidata, Project Gutenberg et Wikisource. L’ingestion applique des limites de sécurité et de ressources propres au média et conserve la provenance de l’extracteur, de l’outil et de sa version.
- **Construction de corpus adaptée au média.** Corpus Builder sépare l’enregistrement de la source, l’extraction/transcription, le repérage des unités source, la structure/segmentation, l’enrichissement, la construction des notices, la révision et la publication. Les contrôles et coordonnées de preuve s’adaptent au média au lieu d’imposer des concepts de page/PDF à toutes les sources. Le même flux peut également s'exécuter en mode sans interface (headless) via la CLI corpus native, qui fige les liaisons de pipeline pour chaque build et écrit un manifeste de reproductibilité.
- **Provenance cELF et autorité des champs.** Les `FieldAssertion` canoniques distinguent dérivation, évaluation, autorité, état de valeur, confiance, preuve, acteur/modèle, identité stable du champ et révision de notice. Une confirmation humaine n’efface pas la provenance du modèle ou d’une procédure déterministe.
- **Révision des notices avec les preuves en contexte.** Les réviseurs peuvent modifier texte et métadonnées, inspecter les `SourceSpan` et les preuves provenant d’autres notices, comparer les révisions, parcourir cartes sémantiques et relations, accepter ou rejeter des suggestions et publier des décisions auditables. Les enregistrements optimistes maintiennent une interface réactive tout en sérialisant les écritures conflictuelles sur une même notice.
- **Schémas de métadonnées configurables et précédents révisés.** Les schémas définissent des champs stables, types, valeurs contrôlées, règles de preuve/révision, indices POS/NER, portée du champ, consignes au modèle et politique de récupération. Les exemples révisés deviennent des précédents bornés et liés à des preuves pour les enrichissements futurs, sans remplacer les décisions canoniques du réviseur.
- **Document Intelligence optionnelle.** Une couche d’analyse dérivée et indépendante du fournisseur peut ajouter entités, coréférence, locuteurs de citations et relations de contenu sémantique. De petits modèles spaCy anglais et français ainsi que LatinCy pour le latin académique et classique sont inclus; d’autres packs linguistiques vérifiés par digest sont gérés par l’administrateur, et un worker BookNLP isolé demeure une amélioration anglaise facultative. Ces annotations restent des analyses reconstruisibles, jamais une preuve source ni une autorité du corpus.
- **Recherche dans des projections dérivées sans les confondre avec le corpus.** ChromaDB stocke des projections sémantiques/de recherche et des caches reconstruisibles, en mode embarqué ou serveur HTTP. Recherche dense, lexicale, MMR, fusion RRF, filtres, routage linguistique et réordonnancement borné par cross-encoder sont disponibles selon le contexte.
- **Research/RAG fondé sur les preuves.** Research prend en charge la récupération hybride, le reranking, un mode de preuves sélectionnées, des budgets de preuve, un dimensionnement optionnel de la récupération sensible à la taille des Records, la génération diffusée et annulable, le rendu déterministe des citations, la persistance des affirmations/supports, la validation des affirmations, la mémoire des réponses/affirmations et l’évaluation par LLM. Les conversations Research sont organisées en fils avec une inspection des preuves liée au tour, un cadrage explicite des relances et des citations MLA 9 déterministes. Les notices dont la provenance est incomplète sont exclues des preuves au lieu d’être considérées silencieusement comme un support valide.
- **Publication de sites de recherche portables.** Works peut exporter des instantanés statiques immuables avec navigation Works/Record, filtres de métadonnées, annotations locales, recherche par mots clés/sémantique/hybride, vecteurs prêts pour le navigateur ou indexation locale Transformers.js, fournisseurs de génération configurés par le lecteur et Research fondé sur les preuves. Les réponses générées lient des citations inline déterministes aux preuves correspondantes, et l’interface publiée dispose de sa propre entrée Vue au-dessus du SDK DerridAI indépendant du framework.
- **Inspection et configuration des pipelines d’IA.** Pipeline Studio sépare la finalité du workflow gérée par le serveur, la famille de stratégies et l’effet savant; expose des entrées/sorties d’étape typées, un câblage résolu, des définitions et affectations versionnées, des traces, des métriques d’échelle/latence/complexité, des ports de réglage de la récupération, des comparaisons non persistantes et des benchmarks à cas fixes. Les étapes de récupération, mémoire, précédents de métadonnées, preuve de révision, récupération, segmentation et enrichissement peuvent être explicites, tandis que les garde-fous de provenance et d’autorité restent des contraintes structurelles.
- **Transports API distincts selon la responsabilité.** REST possède les commandes et mutations; une façade GraphQL cELF en lecture seule compose des lectures typées; un canal WebSocket authentifié envoie les notifications d’opérations en temps réel. Les messages temps réel ne constituent jamais l’état canonique et les clients peuvent se resynchroniser depuis REST/GraphQL.
- **Recherche multi-utilisateur contrôlée.** Les rôles intégrés Administrator et Researcher, ainsi que des rôles personnalisés limités aux fonctions sûres pour les chercheurs, sont appliqués par l’interface et l’API. Le texte source visible par les chercheurs est résumé à la frontière API, les jobs sont associés à leur propriétaire et les mutations corpus/système réservées aux administrateurs restent inaccessibles.
- **Travail de longue durée observable et pages utilisables pendant les changements de données.** Les builds de corpus, la révision LLM, RAG, la notation, les imports, le travail avec modèles/packs linguistiques et les mises à jour vectorielles apparaissent comme des opérations annulables avec instantanés/historique durables et progression en temps réel. Les notifications de changement de ressource déclenchent des relectures canoniques sans faire de l’état WebSocket une source d’autorité, et les espaces de travail chargés progressivement conservent un contenu utilisable, isolent les échecs et rejettent les réponses obsolètes.
- **Interface accessible et multilingue.** L’anglais et le français canadien sont les locales de première classe avec parité de clés imposée; la couverture des README est plus large. WCAG 2.2 AA, clavier, focus visible, reflow, réduction des animations, couleurs forcées/contraste élevé et tests de chaînes longues/localisation font partie des critères de livraison. Le Centre d’aide est orienté recherche, sensible aux rôles, mettable en favori, et comprend des raccourcis par tâche, des guides de navigation, des FAQ de workflow et un glossaire technique/en langage clair.
- **Sauvegarde de l’environnement de recherche.** Sauvegarde/restauration couvre espaces de travail, historique d’audit, profils de fournisseurs, actifs source, état système/provenance et collections Chroma avec leurs embeddings.

## État actuel de `master`

Le résumé ci-dessous décrit la version Haverhill.

- **Research devient un espace de fils.** Des fils persistants groupés par date remplacent les exécutions isolées; chaque tour dispose d'une seule commande d'inspection avec des preuves et affirmations liées à la provenance, plus la recherche dans le fil, les épingles propres au propriétaire, l'export, la comparaison de tours et un cadrage explicite des relances. Les réponses citent de manière déterministe en MLA 9 avec des Works Cited générés.
- **L'ancrage de Research est plus strict.** L'intention de l'utilisateur prime sur la portée inférée, la portée explicite multi-œuvre est respectée, les preuves épinglées restent dans leur préréglage, et le contrat de génération — forme de sortie, marqueurs de preuve, traçabilité des insuffisances — est validé avant l'acceptation d'une réponse.
- **La génération est flexible côté moteur.** Ollama natif ou n'importe quel point compatible OpenAI (par exemple un serveur Basalt local) peut piloter la génération avec un réglage neutre d'effort de raisonnement, tandis que les embeddings restent sur Ollama — désormais qwen3-embedding:0.6b par défaut, avec bge-m3 comme solution de repli compatible.
- **Corpus Builder s'annule proprement et peut fonctionner sans interface.** L'annulation coopérative atteint chaque passe de build non bornée, le profil Document Intelligence « none » est respecté, la progression en direct nomme la passe réellement en cours, et la CLI corpus native produit des manifestes de reproductibilité à partir de liaisons de pipeline figées.
- **Le durcissement de la mémoire et du cycle de vie traverse l'application.** Les scans Chroma, Research et Response Library sont bornés et paginés, les historiques de jobs sont chargés à la demande, l'admission de synchro unique est atomique, l'annulation est sans condition de course, et un double audit du code a corrigé des défauts de justesse et de provenance dans toutes les zones sources.
- **Le frontend est router-first et chargé progressivement.** La navigation gérée par le routeur couvre chaque espace de travail, le chargement progressif conserve un contenu utilisable pendant les relectures, la propriété de l'état est bornée au domaine avec une isolation navigateur par compte, l'invalidation réactive remplace les balayages DOM, et le runtime historique est entièrement retiré.
- **La documentation et les audits ont clos le cycle.** Une revue documentaire a corrigé des contrats obsolètes et enregistré les exigences Research livrées (PRD-RES-020…025), les bases DOM historiques ont été régénérées, AGENTS.md a été rafraîchi, et la famille de README en 12 langues a été synchronisée.

Voir le [Guide de l’utilisateur](docs/USER_GUIDE.md) pour la référence complète des fonctionnalités.

## Modèle de traçabilité cELF

Le modèle savant de DerridAI suit la distinction cELF entre l’état documentaire/savant faisant autorité et les projections informatiques reconstruisibles. À traçabilité complète, le chemin conceptuel est :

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

Ainsi, une affirmation générée peut être auditée en remontant vers son support, sa preuve, la révision de notice, le segment source et le document source. Embeddings, rang de récupération, scores de reranker, caches, état de l’interface et autres valeurs propres à une opération restent des états dérivés; ils ne deviennent pas des propriétés intrinsèques de la notice source.

Voir [SPECIFICATION.md](SPECIFICATION.md) pour la spécification normative cELF 1.0.

## Architecture

Les frontières de dépendance et d’autorité de premier niveau de DerridAI sont :

```mermaid
flowchart LR
    Browser["web · application navigateur Vue 3"]

    subgraph API["api · FastAPI"]
        REST["REST commands + mutations"]
        GQL["façade GraphQL de lecture"]
        WS["notifications WebSocket"]
        Reads["services de lecture cELF"]
        Domains["Corpus · Research · Pipelines · Jobs"]
    end

    Canonical["État savant canonique<br/>sources · records · revisions · assertions · evidence"]
    System["État serveur durable<br/>SQLite"]
    Chroma["Projections dérivées/reconstruisibles<br/>Chroma + embeddings + caches"]
    Providers["LLM / embedding providers"]
    NLP["Worker document-nlp facultatif"]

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

Pour les développeurs qui travaillent au sein d’un sous-système, les cartes locales sont plus spécifiques que cette vue d’ensemble :

- [Carte applicative du backend](api/app/README.md)
- [Architecture des tests backend](tests/README.md)
- [Pipelines computationnels](api/app/pipelines/README.md)
- [Espace de travail frontend](web/README.md)
- [Carte applicative du frontend](web/src/README.md)
- [Couche de domaine du frontend](web/src/domain/README.md)
- [Composants frontend](web/src/components/README.md)
- [Clients API du frontend](web/src/api/README.md)
- [Fonctionnalité frontend de Corpus Builder](web/src/features/corpus-builder/README.md)
- [Composants de Corpus Builder](web/src/components/corpus-builder/README.md)
- [Composants de Pipeline Studio](web/src/components/pipelines/README.md)
- [Architecture des tests frontend](web/tests/README.md)

### Contribuer par domaine

| Si vous voulez modifier…                         | Commencez ici                                                                                                                                                                            |
| ------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Comportement backend/domaine                     | [`api/README.md`](api/README.md) → [`api/app/README.md`](api/app/README.md)                                                                                                              |
| Comportement de route/espace de travail frontend | [`web/README.md`](web/README.md) → [`web/src/README.md`](web/src/README.md)                                                                                                              |
| Composants UI réutilisables ou Storybook         | [`web/src/components/README.md`](web/src/components/README.md)                                                                                                                           |
| Corpus Builder                                   | [`web/src/features/corpus-builder/README.md`](web/src/features/corpus-builder/README.md) et [`web/src/components/corpus-builder/README.md`](web/src/components/corpus-builder/README.md) |
| Pipeline Studio                                  | [`api/app/pipelines/README.md`](api/app/pipelines/README.md) et [`web/src/components/pipelines/README.md`](web/src/components/pipelines/README.md)                                       |
| Tests / responsabilité CI                        | [`tests/README.md`](tests/README.md) et [`web/tests/README.md`](web/tests/README.md)                                                                                                     |

Lisez [`docs/CODE_READABILITY.md`](docs/CODE_READABILITY.md) avant tout refactorage. Il consigne les conventions de nommage, de documentation, d’imbrication et de préservation de la provenance, ainsi que les principaux pièges du code legacy/d’état dérivé.

### Services d’exécution

- `web` — Vue 3, TypeScript, Pinia, Vue Router, Vite, PDF.js et nginx. C’est l’application navigateur; elle proxifie `/api/` et consomme REST, GraphQL et les notifications temps réel. Storybook est un profil de développement facultatif.
- `api` — Python 3.12, FastAPI, Strawberry GraphQL, le client ChromaDB, PyMuPDF, sentence-transformers et spaCy. C’est la frontière applicative faisant autorité pour l’authentification, les opérations source/corpus, les lectures cELF, la provenance, RAG, les pipelines, les jobs et l’état système.
- `document-nlp` — worker BookNLP facultatif et isolé pour Document Intelligence en anglais. Il reçoit du texte révisé borné et n’a aucune autorité sur le corpus.
- `chroma` — serveur HTTP Chroma facultatif. `PersistentClient` embarqué reste le mode par défaut; les deux modes stockent des projections de recherche/vectorielles dérivées.
- `ollama` — service Ollama local facultatif. DerridAI peut aussi utiliser Ollama déjà actif sur l’hôte ou tout endpoint compatible OpenAI configuré.

La pile Compose par défaut démarre `web` et `api`; les autres services sont des profils facultatifs ou des fournisseurs externes.

### Autorité et persistance

DerridAI ne traite volontairement pas tous les stockages comme également autoritatifs :

- **État savant canonique** — actifs/identité des sources, notices et révisions, assertions de champ, décisions de révision, liens exacts de preuve/support et état de publication.
- **État serveur durable** — authentification et état système/provenance/jobs/pipelines dans SQLite sous `./data`.
- **État dérivé/reconstruisible** — index Chroma, embeddings, projections d’exemples de métadonnées, scores de récupération, projections de contenu sémantique, sorties Document Intelligence et caches.
- **État d’espace de travail du navigateur** — préférences et travail non enregistré, séparés de l’autorité du corpus.

### Séparation des transports

- **REST** : toutes les commandes et mutations, notamment imports, décisions de révision, jobs, publication, administration, sauvegarde et restauration.
- **GraphQL** : façade de requêtes typées cELF en lecture seule à `POST /api/graphql`; aucune racine mutation ou subscription.
- **WebSocket** : canal authentifié de notifications à `WS /api/ws/events`; jamais source de vérité.

Pour le détail des modules, frontières de persistance et flux de données, voir [Architecture](docs/ARCHITECTURE.md), [GraphQL](docs/GRAPHQL.md) et [Realtime](docs/REALTIME.md).

## Démarrage

Voici les étapes prises en charge à partir d’un checkout propre.

### 1. Prérequis

Installez Git, Docker Engine/Desktop avec la commande `docker compose` et un endpoint LLM. La configuration par défaut attend Ollama sur l’hôte.

Modèles par défaut :

```text
gemma4:e2b
qwen3-embedding:0.6b
```

### 2. Cloner et configurer

```bash
git clone https://github.com/ajschlosser/DerridAI.git
cd DerridAI
cp .env.example .env
```

PowerShell :

```powershell
Copy-Item .env.example .env
```

Avec Docker Desktop sous WSL, définissez `HOST_UID` et `HOST_GID` dans `.env` avec la sortie de `id -u` et `id -g` afin que les fichiers SQLite/Chroma montés par bind restent la propriété de votre utilisateur hôte.

N’exportez pas globalement dans votre shell les variables de stockage de test de DerridAI telles que `CHROMA_DATA_ROOT`, `AUTH_DB_PATH`, `SYSTEM_DB_PATH` ou `CHROMA_PATH`. Compose interpole les variables exportées avant de transmettre les valeurs du fichier au conteneur.

### 3. Mettre les modèles configurés à disposition

Avec Ollama déjà actif sur l’hôte :

```bash
ollama pull gemma4:e2b
ollama pull qwen3-embedding:0.6b
```

Le `.env.example` par défaut utilise :

```env
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL=gemma4:e2b
OLLAMA_EMBED_MODEL=qwen3-embedding:0.6b
EMBEDDING_PROVIDER=ollama
```

Ou utilisez le service Ollama facultatif de Compose :

```bash
docker compose --profile ollama up -d ollama
docker compose exec ollama ollama pull gemma4:e2b
docker compose exec ollama ollama pull qwen3-embedding:0.6b
```

Puis définissez `OLLAMA_BASE_URL=http://ollama:11434` dans `.env`.

La génération (chat) et les embeddings sont indépendants. Ollama demeure le moteur de génération par défaut (`OLLAMA_MODEL`) et le fournisseur d’embeddings par défaut (`OLLAMA_EMBED_MODEL`). Pour générer avec n’importe quel serveur compatible OpenAI à la place — par exemple un endpoint [Basalt](https://github.com/jesdga95/basalt) local — définissez `OPENAI_COMPAT_BASE_URL` et `OPENAI_COMPAT_MODEL` (le `.env.example` fourni documente la valeur par défaut de la passerelle exécutée sur l’hôte) et sélectionnez un profil de fournisseur compatible OpenAI, les embeddings restant sur Ollama. `LLM_REASONING_EFFORT=none` (la valeur par défaut) supprime le raisonnement activé par défaut dans les moteurs qui raisonne par défaut, en gardant la sortie savante structurée déterministe et peu coûteuse.

### 4. Démarrer DerridAI

```bash
docker compose config --quiet
docker compose up -d --build
```

Endpoints par défaut :

- Application : <http://localhost:8181>
- API : <http://127.0.0.1:8000>
- Documentation OpenAPI : <http://127.0.0.1:8000/docs>

Au premier lancement, créez le compte administrateur initial dans le navigateur. Aucun identifiant par défaut n’est fourni.

### 5. Vérifier l’installation

```bash
docker compose ps
curl -fsS http://127.0.0.1:8000/api/live
```

La réponse de liveness doit contenir `"ok": true`, la version de l’application et, lorsqu’il est disponible, le commit Git intégré.

Pour un diagnostic plus étendu :

```bash
./scripts/diagnose.sh
```

PowerShell :

```powershell
.\scripts\diagnose.ps1
```

### 6. Services facultatifs

```bash
# Ollama local
docker compose --profile ollama up -d ollama

# Serveur HTTP Chroma (puis CHROMA_MODE=http)
docker compose --profile chroma up -d chroma

# Extension BookNLP anglaise pour Document Intelligence
docker compose --profile document-nlp up -d document-nlp

# Surface de développement Storybook
docker compose --profile dev up storybook
```

Consultez [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) avant d’activer ou d’installer des packs de langue NLP.

### 7. Arrêter ou reconstruire

```bash
docker compose down

# après récupération de changements
docker compose down
docker compose up -d --build
```

Si une ancienne version a laissé des fichiers appartenant à root sous `data/`, exécutez `./scripts/fix-data-permissions.sh` sur les hôtes de type Unix pris en charge.

## Développement

La CI utilise Python 3.12 et Node 22.

Environnement backend/tests :

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install -r api/requirements-dev.txt
```

Environnement frontend :

```bash
cd web
npm ci --no-audit --no-fund
npx playwright install chromium
cd ..
```

Contrôles locaux rapides :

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

Utilisez `npm run format:repo` depuis `web/` pour formater tous les fichiers source, de configuration et de documentation pris en charge par Prettier dans le dépôt. Les snapshots HTML DOM legacy générés sont volontairement exclus.

Pour un contrôle local sensible aux changements, exécutez `scripts/preflight.sh` depuis la racine du dépôt après avoir installé les deux environnements. Il sélectionne les contrôles à partir du diff et vérifie que la branche n’est pas en retard sur `origin/master`; les suites de test navigateur restent détenues par la CI.

Pour la couverture navigateur, Storybook, la parité CI et les règles de contribution, voir [CONTRIBUTING.md](CONTRIBUTING.md).

## Choisir un domaine de contribution

Commencez par la carte architecturale la plus étroite pour la partie que vous comptez modifier. Cela évite d’apprendre tout le dépôt avant de faire une contribution ciblée.

| Domaine de modification             | Commencez ici                                                                                                                                                                      | Frontière importante / piège courant                                                                                                                                                 |
| ----------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Ingestion et extraction des sources | [Carte backend](api/app/README.md), [sécurité de l’ingestion](docs/INGESTION_VALIDATION.md)                                                                                        | Traitez chaque source comme des données inertes et non fiables; préservez les localisateurs propres au média et la provenance de l’extracteur.                                       |
| Corpus Builder et révision          | [Carte applicative du backend](api/app/README.md), [fonctionnalité frontend](web/src/features/corpus-builder/README.md), [composants](web/src/components/corpus-builder/README.md) | `corpus/corpus_builder.py` et `PdfCorpusBuilder.vue` sont les propriétaires de l’orchestration/de la compatibilité, pas les emplacements par défaut pour la nouvelle logique métier. |
| Métadonnées, assertions et preuves  | [Schémas de métadonnées](docs/METADATA_SCHEMAS.md), [Metadata Memory](docs/METADATA_MEMORY.md), [contexte du projet](docs/PROJECT_CONTEXT.md)                                      | Distinguez dérivation, évaluation, autorité, état de valeur, révision et preuves; ne les aplatissez pas dans une seule valeur ou un seul indicateur.                                 |
| Research, récupération et pipelines | [Pipeline backend](api/app/pipelines/README.md), [Pipeline UI](web/src/components/pipelines/README.md), [architecture](docs/ARCHITECTURE.md)                                       | Les scores et index de récupération sont des états dérivés. La liaison exacte preuve/support est un état savant déterministe.                                                        |
| REST, GraphQL ou temps réel         | [Carte backend](api/README.md), [clients API frontend](web/src/api/README.md), [GraphQL](docs/GRAPHQL.md), [temps réel](docs/REALTIME.md)                                          | REST possède les mutations; GraphQL est en lecture seule; les messages WebSocket signalent les changements et doivent être suivis de lectures canoniques.                            |
| Interface ou état frontend          | [Espace de travail frontend](web/README.md), [carte applicative](web/src/README.md), [couche de domaine](web/src/domain/README.md)                                                 | Conservez les chaînes visibles dans l’i18n, préservez le comportement WCAG et évitez les nouvelles dépendances envers le runtime de compatibilité restant.                           |
| Sites de recherche statiques / SDK  | [Espace de travail frontend](web/README.md), `web/site/`, `web/sdk/`, `api/app/site_publication.py`                                                                                | Les fichiers générés `api/app/site_assets/derridai-*.js` sont des sorties de build; modifiez leurs sources TypeScript/Vue et régénérez-les.                                          |
| Tests et CI                         | [Tests backend](tests/README.md), [tests frontend](web/tests/README.md), [contribution](CONTRIBUTING.md)                                                                           | Les tests de contrat sont volontairement séparés de la large exécution backend; les snapshots de caractérisation ne changent que pour des changements de comportement compris.       |
| cELF/spécification ou exigences     | [SPECIFICATION.md](SPECIFICATION.md), [exigences](docs/requirements/README.md)                                                                                                     | Préservez les identifiants normatifs d’exigence et la traçabilité; le détail d’implémentation ne doit pas redéfinir silencieusement la sémantique cELF.                              |

## Carte du dépôt

- `api/app/` — backend FastAPI : workflows source/corpus, services de lecture cELF, GraphQL, temps réel, provenance, pipelines, RAG, fournisseurs, persistance et jobs.
- `web/src/` — application Vue 3 : vues, composants, stores Pinia, routage, clients API, client temps réel, modules de domaine et la couche de compatibilité legacy isolée, de plus en plus réduite.
- `web/sdk/` — SDK TypeScript indépendant du framework pour le chargement de publications, la récupération locale, les citations, les annotations, l’injection de fournisseurs et Research.
- `web/site/` — point d’entrée Vue du site généré et adaptateur de compatibilité pour le runtime de sites de recherche portables.
- `booknlp-worker/` — worker BookNLP facultatif et isolé pour Document Intelligence.
- `tests/` — tests backend, régression, contrats, cohérence de version et architecture.
- `web/tests/frontend/` — tests Vitest de composants/domaine.
- `web/tests/e2e/` — couverture Playwright de l’application, Storybook, accessibilité et caractérisation.
- `docs/` — contrats d’architecture/domaines actuels et notes de version historiques.
- `data/` — état local d’exécution; ignoré par Git sauf fichiers de réservation. Ne jamais en committer le contenu.

## Documentation

Commencez par les documents décrivant le comportement actuel :

- [Guide de l’utilisateur](docs/USER_GUIDE.md) — fonctionnalités et workflows
- [Architecture](docs/ARCHITECTURE.md) — limites d’exécution, autorité, persistance et flux de données
- [Spécification cELF 1.0](SPECIFICATION.md) — modèle normatif et exigences de conformité
- [Contexte du projet](docs/PROJECT_CONTEXT.md) — rationale savante et capacités implémentées/intentionnelles
- [GraphQL](docs/GRAPHQL.md) — façade de requêtes cELF en lecture seule
- [Realtime](docs/REALTIME.md) — protocole de notification WebSocket et resynchronisation
- [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) — analyse linguistique dérivée et packs de langue
- [Ingestion des sources](docs/INGESTION_VALIDATION.md) — sécurité, limites de ressources et fidélité d’extraction
- [Schémas de métadonnées](docs/METADATA_SCHEMAS.md) — contrats de champs configurables et consignes au modèle
- [Mémoire des métadonnées](docs/METADATA_MEMORY.md) — précédents révisés et frontières d’autorité
- [Migration FieldAssertion](docs/FIELD_ASSERTION_MIGRATION.md) — modèle d’assertion canonique et travail de compatibilité
- [Lisibilité du code](docs/CODE_READABILITY.md) — conventions de nommage, documentation, logique complexe et refactorage
- [CONTRIBUTING.md](CONTRIBUTING.md) et [AGENTS.md](AGENTS.md) — règles de développement et contrôles de qualité

L’historique des versions se trouve dans [CHANGELOG.md](CHANGELOG.md) et `docs/notes/<version>.md`. Les notes de version spécifiques à une version sont des archives historiques, pas la description de l’architecture actuelle ni un backlog.

## Licence

DerridAI est distribué sous la [GNU Affero General Public License v3.0](LICENSE).

Copyright © 2026 Aaron John Schlosser, PhD. L’application affiche également © 2026 The New England Transcendental Club of California.
