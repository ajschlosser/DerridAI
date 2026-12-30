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

![Логотип DerridAI](https://repository-images.githubusercontent.com/1336867942/1ef2d928-ee57-480e-addb-5caf6acc1754)

[English](README.md) · [Français](README.fr.md) · [Español](README.es.md) · [Português](README.pt.md) · [Deutsch](README.de.md) · [Italiano](README.it.md) · [Magyar](README.hu.md) · [Русский](README.ru.md) · [हिन्दी](README.hi.md) · [বাংলা](README.bn.md) · [العربية](README.ar.md) · [简体中文](README.zh-CN.md)

DerridAI — локальная исследовательская среда с сохранением происхождения данных для построения, проверки, поиска и запросов по научным корпусам. В одном Docker-приложении она объединяет загрузку источников, построение корпуса с участием исследователя, обогащение метаданных с привязкой к доказательствам, производные векторные/поисковые индексы и retrieval-augmented generation (RAG), основанную на доказательствах.

DerridAI также является исходной референсной реализацией **cELF 1.0 — Capta-Enriched Locatable Factum**, архитектуры данных для ИИ-ассистированной документальной работы, сохраняющей происхождение и трассируемость. Система отдельно хранит и позволяет проверять идентичность источника, идентичность и ревизию записи, утверждения метаданных, доказательства, сгенерированные утверждения и связи поддержки, не сводя всё это к непрозрачной векторной базе.

Текущая версия: **0.83.0 — Haverhill** ([примечания к выпуску](docs/notes/0.83.0.md)). Этот README описывает выпуск Haverhill.

## Что умеет DerridAI

- **Получение и загрузка разнородных источников.** Поддерживаются PDF, обычный текст, RTF, DOCX, изображения и аудио; импорт URL и Project Gutenberg; Corpus Capture для обнаружения и получения произведений через адаптеры Wikidata, Project Gutenberg и Wikisource. При загрузке применяются ограничения безопасности и ресурсов с учётом типа носителя, а также сохраняются данные об экстракторе, инструменте и версии.
- **Построение корпуса с учётом типа носителя.** Corpus Builder разделяет регистрацию источника, извлечение/транскрипцию, сопоставление source units, структуру/сегментацию, обогащение, создание записей, проверку и публикацию. Элементы управления и координаты доказательств соответствуют конкретному носителю, а не навязывают понятия PDF/страниц всем типам источников. Тот же workflow может выполняться без интерфейса (headless) через нативный CLI корпусов, который замораживает привязки pipeline для каждой сборки и записывает манифест воспроизводимости.
- **Сохранение cELF-происхождения и авторитетности полей.** Канонические `FieldAssertion` различают происхождение значения, результат оценки, авторитетность, состояние значения, уверенность, доказательства, автора/модель, стабильную идентичность поля и ревизию записи. Подтверждение человеком не стирает исходное происхождение значения.
- **Проверка записей вместе с контекстом доказательств.** Рецензент может редактировать текст и метаданные, просматривать `SourceSpan` и доказательства из других записей, сравнивать ревизии, переходить по семантическим картам и связям, принимать/отклонять предложения и публиковать аудируемые решения. Оптимистические сохранения сохраняют отзывчивость интерфейса, а конфликтующие изменения одной записи сериализуются.
- **Настраиваемые схемы метаданных и проверенные прецеденты.** Схемы задают стабильные поля, типы, контролируемые значения, требования к доказательствам/проверке, POS/NER-подсказки, область действия поля, инструкции модели и политику retrieval. Проверенные примеры могут использоваться как ограниченные, привязанные к доказательствам прецеденты для последующего обогащения, не заменяя канонические решения рецензента.
- **Опциональный Document Intelligence.** Независимый от провайдера производный слой анализа может добавлять сущности, кореференцию, говорящих в цитатах и семантические связи содержания. Поставляются небольшие модели spaCy для английского и французского плюс LatinCy для академической/классической латыни; другие языковые пакеты с проверкой digest администрируются администратором, а изолированный BookNLP worker остаётся дополнительным английским средством анализа. Эти аннотации остаются перестраиваемым анализом, а не доказательством источника или авторитетным состоянием корпуса.
- **Поиск по производным проекциям без смешения их с корпусом.** ChromaDB хранит перестраиваемые семантические/поисковые проекции и кэши в embedded- или HTTP-режиме. Доступны dense, lexical и MMR retrieval, reciprocal-rank fusion, фильтры, языковая маршрутизация и ограниченный cross-encoder reranking.
- **Research/RAG, основанный на доказательствах.** Research поддерживает гибридный retrieval, reranking, режим выбранных доказательств, бюджеты доказательств, опциональный подбор размера retrieval с учётом размера Record, потоковую/отменяемую генерацию, детерминированное оформление цитат, сохранение claim/support-связей, проверку утверждений, память ответов/утверждений и LLM grading. Разговоры Research организуются как потоки с проверкой доказательств, привязанной к ходу, явной границы последующих вопросов и детерминированными цитатами MLA 9. Записи с неполной provenance исключаются из доказательств, а не считаются молча допустимой поддержкой.
- **Публикация переносимых исследовательских сайтов.** Works может экспортировать неизменяемые статические snapshot-ы с навигацией Works/Record, фильтрами метаданных, локальными аннотациями, keyword/semantic/hybrid-поиском, векторами для браузера или локальной индексацией Transformers.js, провайдерами генерации, настраиваемыми читателем, и Research на основе доказательств. Сгенерированные ответы связывают детерминированные inline-цитаты с соответствующими доказательствами, а публикуемый интерфейс имеет собственный Vue entrypoint поверх framework-neutral DerridAI SDK.
- **Просмотр и настройка ИИ-конвейеров.** Pipeline Studio разделяет серверные назначения рабочего процесса, семейства стратегий и научные эффекты; отображает типизированные входы/выходы стадий, разрешённую схему связей, версионируемые определения и назначения, трассы, метрики масштаба/latency/сложности, порты настройки retrieval, непостоянные сравнения и фиксированные benchmark-запуски. Стадии retrieval, memory, metadata-precedent, reviewer-evidence, recovery, сегментации и enrichment могут быть явными, при этом provenance/authority gates остаются структурными ограничениями.
- **Разделение API-транспортов по ответственности.** REST отвечает за команды и мутации; read-only cELF-aware GraphQL façade — за типизированные чтения; аутентифицированный WebSocket — за realtime-уведомления об операциях. Realtime-сообщения никогда не являются каноническим состоянием, а клиент может пересинхронизироваться через REST/GraphQL.
- **Контролируемая многопользовательская работа.** Встроенные роли Administrator и Researcher и настраиваемые безопасные роли применяются и в UI, и в API. Текст источника, выдаваемый исследователю, суммируется на границе API, задания scoped по владельцу, а административные мутации корпуса/системы недоступны.
- **Наблюдаемость долгих операций и работоспособность страниц при изменении данных.** Построение корпуса, LLM review, RAG, grading, импорт, работа с моделями/языковыми пакетами и vector upserts отображаются как отменяемые операции с долговечными snapshots/history и realtime-прогрессом. Уведомления об изменении ресурсов запускают канонический refetch, не делая состояние WebSocket авторитетным, а прогрессивно загружаемые workspaces сохраняют полезный контент, изолируют сбои и отбрасывают устаревшие ответы.
- **Доступный и многоязычный интерфейс.** Английский и канадский французский — первичные UI-locale с обязательной паритетностью ключей; README доступны на большем числе языков. WCAG 2.2 AA, клавиатура, видимый фокус, reflow, reduced motion, forced-colors/high-contrast и проверки длинных строк/локализации являются критериями релиза. Help Center ориентирован на поиск, учитывает роли, поддерживает закладки и включает сокращения для задач, подсказки по маршрутам, FAQ по рабочим процессам, а также глоссарий, объясняющий термины технически и простым языком.
- **Резервное копирование исследовательской среды.** Backup/restore охватывает workspace, историю аудита, профили провайдеров, source assets, системное/provenance-состояние и коллекции Chroma с embeddings.

## Текущее состояние `master`

Ниже приведено краткое описание выпуска Haverhill.

- **Research — это пространство потоков.** Постоянные потоки, сгруппированные по датам, заменяют изолированные запуски; у каждого хода есть единый элемент управления проверкой с привязанными к provenance доказательствами и claims, а также поиск внутри потока, pins владельца, экспорт, сравнение ходов и явная граница последующих вопросов. Ответы цитируют детерминированно по MLA 9 с формируемым Works Cited.
- **Grounding Research стал строже.** Намерение пользователя имеет приоритет над выведенной областью, явная многотомная область соблюдается, привязанные доказательства остаются внутри своего preset, а контракт генерации — форма вывода, маркеры доказательств, трассируемость недостаточности — проверяется до принятия ответа.
- **Генерация гибка по движкам.** Нативный Ollama или любой OpenAI-совместимый endpoint (например, локальный сервер Basalt) может обслуживать генерацию с нейтральной настройкой усилия рассуждения, пока embeddings остаются на Ollama — теперь по умолчанию qwen3-embedding:0.6b, с bge-m3 как совместимым запасным вариантом.
- **Corpus Builder корректно отменяется и может работать headless.** Кооперативная отмена достигает каждого неограниченного прохода сборки, профиль Document Intelligence «none» соблюдается, живой прогресс называет действительно выполняющийся проход, а нативный CLI корпусов создаёт манифесты воспроизводимости из замороженных привязок pipeline.
- **Усиление памяти и жизненного цикла охватывает всё приложение.** Сканы Chroma, Research и Response Library ограничены и постраничны, истории jobs загружаются по требованию, допуск единственной синхронизации атомарен, отмена свободна от гонок, а двухпроходный аудит кода исправил дефекты корректности и provenance во всех областях исходного кода.
- **Frontend стал router-first и прогрессивно загружаемым.** Навигация, управляемая router-ом, покрывает каждое рабочее пространство, прогрессивная загрузка сохраняет полезное содержимое во время обновлений, владение состоянием ограничено доменами с изоляцией браузера на аккаунт, реактивная инвалидация заменяет DOM-сканы, а legacy runtime полностью удалён.
- **Документация и аудиты закрыли цикл.** Документарная проверка исправила устаревшие контракты и зафиксировала поставленные требования Research (PRD-RES-020…025), legacy DOM-базы были перегенерированы, AGENTS.md обновлён, а семейство README на 12 языках синхронизировано.

Полное описание функций см. в [Руководстве пользователя](docs/USER_GUIDE.md).

## Модель трассируемости cELF

Научная модель данных DerridAI следует различию cELF между авторитетным документальным/научным состоянием и перестраиваемыми вычислительными проекциями. При полной трассируемости концептуальная цепочка выглядит так:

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

Это позволяет аудировать сгенерированное утверждение в обратном направлении до его support, evidence, revision записи, source span и source document. Embeddings, retrieval rank, reranker score, кэши, UI state и другие значения конкретной операции остаются производным состоянием и не становятся собственными свойствами исходной записи.

Нормативная спецификация cELF 1.0 находится в [SPECIFICATION.md](SPECIFICATION.md).

## Архитектура

Верхнеуровневые границы зависимостей и авторитетности DerridAI таковы:

```mermaid
flowchart LR
    Browser["web · браузерное приложение на Vue 3"]

    subgraph API["api · FastAPI"]
        REST["команды и мутации REST"]
        GQL["GraphQL-фасад для чтения"]
        WS["WebSocket-уведомления"]
        Reads["сервисы чтения cELF"]
        Domains["Corpus · Research · Pipelines · Jobs"]
    end

    Canonical["Каноническое научное состояние<br/>источники · записи · ревизии · утверждения · доказательства"]
    System["Долговечное состояние, принадлежащее серверу<br/>SQLite"]
    Chroma["Производные/перестраиваемые проекции<br/>Chroma + embeddings + кэши"]
    Providers["Провайдеры LLM / embeddings"]
    NLP["Опциональный worker document-nlp"]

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

Для разработчиков, работающих внутри подсистемы, локальные карты конкретнее этого обзора:

- [Карта backend-приложения](api/app/README.md)
- [Архитектура backend-тестов](tests/README.md)
- [Вычислительные конвейеры](api/app/pipelines/README.md)
- [Workspace frontend](web/README.md)
- [Карта frontend-приложения](web/src/README.md)
- [Domain-слой frontend](web/src/domain/README.md)
- [Компоненты frontend](web/src/components/README.md)
- [API-клиенты frontend](web/src/api/README.md)
- [Функция Corpus Builder во frontend](web/src/features/corpus-builder/README.md)
- [Компоненты Corpus Builder](web/src/components/corpus-builder/README.md)
- [Компоненты Pipeline Studio](web/src/components/pipelines/README.md)
- [Архитектура frontend-тестов](web/tests/README.md)

### Вклад по областям

| Если вы хотите изменить…                      | Начните здесь                                                                                                                                                                           |
| --------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Поведение backend/domain                      | [`api/README.md`](api/README.md) → [`api/app/README.md`](api/app/README.md)                                                                                                             |
| Поведение маршрутов/workspace frontend        | [`web/README.md`](web/README.md) → [`web/src/README.md`](web/src/README.md)                                                                                                             |
| Переиспользуемые UI- или Storybook-компоненты | [`web/src/components/README.md`](web/src/components/README.md)                                                                                                                          |
| Corpus Builder                                | [`web/src/features/corpus-builder/README.md`](web/src/features/corpus-builder/README.md) и [`web/src/components/corpus-builder/README.md`](web/src/components/corpus-builder/README.md) |
| Pipeline Studio                               | [`api/app/pipelines/README.md`](api/app/pipelines/README.md) и [`web/src/components/pipelines/README.md`](web/src/components/pipelines/README.md)                                       |
| Тесты / ответственность CI                    | [`tests/README.md`](tests/README.md) и [`web/tests/README.md`](web/tests/README.md)                                                                                                     |

Перед рефакторингом прочитайте [`docs/CODE_READABILITY.md`](docs/CODE_READABILITY.md). В нём зафиксированы соглашения по именованию, документации, вложенности и сохранению происхождения данных, а также основные ловушки в legacy/derived-state коде.

### Сервисы выполнения

- `web` — Vue 3, TypeScript, Pinia, Vue Router, Vite, PDF.js и nginx. Браузерное приложение; проксирует `/api/` и использует REST, GraphQL и realtime-уведомления. Storybook — опциональный dev-профиль.
- `api` — Python 3.12, FastAPI, Strawberry GraphQL, ChromaDB client, PyMuPDF, sentence-transformers и spaCy. Авторитетная граница приложения для authentication, источников/corpus, cELF reads, provenance, RAG, pipelines, jobs и состояния системы.
- `document-nlp` — опциональный изолированный BookNLP worker для английского Document Intelligence. Получает ограниченный проверенный текст и не имеет авторитета над corpus.
- `chroma` — опциональный HTTP Chroma server. Embedded `PersistentClient` остаётся режимом по умолчанию; оба режима хранят производные поисковые/векторные projections.
- `ollama` — опциональный локальный Ollama service. DerridAI также может использовать Ollama, уже работающий на host, или любой настроенный OpenAI-compatible endpoint.

Стандартный Compose запускает `web` и `api`; остальные сервисы — опциональные профили или внешние провайдеры.

### Авторитетность и хранение

DerridAI сознательно не считает все хранилища одинаково авторитетными:

- **Каноническое научное состояние** — source assets/identity, записи и ревизии, field assertions, решения рецензентов, точные evidence/support bindings и состояние публикации.
- **Долговечное серверное состояние** — auth и system/provenance/job/pipeline state в SQLite под `./data`.
- **Производное/перестраиваемое состояние** — индексы Chroma, embeddings, metadata exemplar projections, retrieval scores, semantic-content projections, Document Intelligence output и кэши.
- **Состояние workspace браузера** — локальные настройки и несохранённая работа отдельно от авторитетного состояния корпуса.

### Разделение транспортов

- **REST**: все команды и мутации — uploads, review decisions, jobs, публикация, администрирование, backup и restore.
- **GraphQL**: read-only типизированная cELF query façade по `POST /api/graphql`; без Mutation и Subscription root.
- **WebSocket**: аутентифицированный realtime notification plane по `WS /api/ws/events`; никогда не source of truth.

Подробное владение модулями, границы хранения и поток данных: [Architecture](docs/ARCHITECTURE.md), [GraphQL](docs/GRAPHQL.md) и [Realtime](docs/REALTIME.md).

## Начало работы

Это поддерживаемые шаги для чистой checkout-копии репозитория.

### 1. Требования

Установите Git, Docker Engine/Desktop с командой `docker compose` и LLM endpoint. По умолчанию ожидается Ollama на хосте.

Модели по умолчанию:

```text
gemma4:e2b
qwen3-embedding:0.6b
```

### 2. Клонирование и настройка

```bash
git clone https://github.com/ajschlosser/DerridAI.git
cd DerridAI
cp .env.example .env
```

PowerShell:

```powershell
Copy-Item .env.example .env
```

При Docker Desktop + WSL задайте `HOST_UID` и `HOST_GID` в `.env` по выводу `id -u` и `id -g`, чтобы файлы SQLite/Chroma, смонтированные через bind mount, оставались в собственности пользователя хоста.

Не экспортируйте глобально в shell переменные тестового хранилища DerridAI, такие как `CHROMA_DATA_ROOT`, `AUTH_DB_PATH`, `SYSTEM_DB_PATH` или `CHROMA_PATH`: Compose интерполирует экспортированные переменные прежде, чем значения из файла будут переданы в контейнер.

### 3. Подготовка настроенных моделей

Если Ollama уже работает на хосте:

```bash
ollama pull gemma4:e2b
ollama pull qwen3-embedding:0.6b
```

Значения по умолчанию в `.env.example`:

```env
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL=gemma4:e2b
OLLAMA_EMBED_MODEL=qwen3-embedding:0.6b
EMBEDDING_PROVIDER=ollama
```

Или используйте опциональный Compose-сервис Ollama:

```bash
docker compose --profile ollama up -d ollama
docker compose exec ollama ollama pull gemma4:e2b
docker compose exec ollama ollama pull qwen3-embedding:0.6b
```

После этого установите `OLLAMA_BASE_URL=http://ollama:11434` в `.env`.

Генерация (chat) и embeddings независимы. Ollama остаётся движком генерации по умолчанию (`OLLAMA_MODEL`) и провайдером embeddings по умолчанию (`OLLAMA_EMBED_MODEL`). Чтобы генерировать через любой OpenAI-compatible сервер — например локальный endpoint [Basalt](https://github.com/jesdga95/basalt) — задайте `OPENAI_COMPAT_BASE_URL` и `OPENAI_COMPAT_MODEL` (в поставляемом `.env.example` задокументировано значение gateway по умолчанию для запуска на хосте) и выберите OpenAI-compatible профиль провайдера, оставляя embeddings на Ollama. `LLM_REASONING_EFFORT=none` (значение по умолчанию) отключает включённое по умолчанию рассуждение в движках, которые «думают» по умолчанию, сохраняя структурированный научный вывод детерминированным и дешёвым.

### 4. Запуск DerridAI

```bash
docker compose config --quiet
docker compose up -d --build
```

Адреса по умолчанию:

- Приложение: <http://localhost:8181>
- API: <http://127.0.0.1:8000>
- OpenAPI: <http://127.0.0.1:8000/docs>

При первом запуске создайте в браузере первую учётную запись администратора. Стандартные credentials не поставляются.

### 5. Проверка установки

```bash
docker compose ps
curl -fsS http://127.0.0.1:8000/api/live
```

Liveness-ответ должен содержать `"ok": true`, версию приложения и, если доступно, встроенный Git commit.

Расширенная диагностика:

```bash
./scripts/diagnose.sh
```

PowerShell:

```powershell
.\scripts\diagnose.ps1
```

### 6. Опциональные сервисы

```bash
# Локальный Ollama
docker compose --profile ollama up -d ollama

# Chroma HTTP server (затем CHROMA_MODE=http)
docker compose --profile chroma up -d chroma

# Английское дополнение BookNLP для Document Intelligence
docker compose --profile document-nlp up -d document-nlp

# Среда разработки Storybook
docker compose --profile dev up storybook
```

Перед включением или установкой NLP language packs см. [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md).

### 7. Остановка или пересборка

```bash
docker compose down

# после получения обновлений
docker compose down
docker compose up -d --build
```

Если старая версия оставила root-owned файлы в `data/`, выполните `./scripts/fix-data-permissions.sh` на поддерживаемой Unix-подобной системе.

## Разработка

CI использует Python 3.12 и Node 22.

Среда backend/тестов:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install -r api/requirements-dev.txt
```

Среда frontend:

```bash
cd web
npm ci --no-audit --no-fund
npx playwright install chromium
cd ..
```

Быстрые локальные проверки:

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

`npm run format:repo` из `web/` форматирует все поддерживаемые Prettier исходники, конфигурацию и документацию. Сгенерированные legacy DOM snapshot HTML намеренно исключены.

Для локальной проверки, учитывающей изменения, запустите `scripts/preflight.sh` из корня репозитория после установки обеих сред. Он выбирает проверки исходя из diff и проверяет, что ветка не отстаёт от `origin/master`; browser suites по-прежнему остаются зоной ответственности CI.

Правила contribution, Storybook, browser coverage и CI parity: [CONTRIBUTING.md](CONTRIBUTING.md).

## Выбор области для вклада

Начните с самой узкой архитектурной карты для той части, которую собираетесь изменить. Это позволяет избежать изучения всего репозитория перед точечным вкладом.

| Область изменения                         | Начните здесь                                                                                                                                                           | Важная граница / частая ловушка                                                                                                                   |
| ----------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| Приём и извлечение источников             | [Карта backend](api/app/README.md), [безопасность ingestion](docs/INGESTION_VALIDATION.md)                                                                              | Считайте каждый источник инертным недостоверными данными; сохраняйте локаторы, специфичные для носителя, и provenance экстрактора.                |
| Corpus Builder и рецензирование           | [Карта backend-приложения](api/app/README.md), [frontend-функция](web/src/features/corpus-builder/README.md), [компоненты](web/src/components/corpus-builder/README.md) | `corpus/corpus_builder.py` и `PdfCorpusBuilder.vue` — владельцы оркестрации/совместимости, а не место по умолчанию для новой domain-логики.       |
| Метаданные, утверждения и доказательства  | [Metadata schemas](docs/METADATA_SCHEMAS.md), [Metadata Memory](docs/METADATA_MEMORY.md), [проектный контекст](docs/PROJECT_CONTEXT.md)                                 | Разделяйте derivation, evaluation, authority, value state, revision и evidence; не сводите их к одному значению или флагу.                        |
| Research, retrieval и конвейеры           | [Pipeline backend](api/app/pipelines/README.md), [Pipeline UI](web/src/components/pipelines/README.md), [архитектура](docs/ARCHITECTURE.md)                             | Retrieval scores и индексы — производное состояние. Точная привязка evidence/support — детерминированное научное состояние.                       |
| REST, GraphQL или realtime                | [Карта backend](api/README.md), [API-клиенты frontend](web/src/api/README.md), [GraphQL](docs/GRAPHQL.md), [realtime](docs/REALTIME.md)                                 | REST владеет мутациями; GraphQL только для чтения; сообщения WebSocket сигнализируют об изменении и должны сопровождаться каноническими чтениями. |
| Frontend UI или состояние                 | [Workspace frontend](web/README.md), [карта приложения](web/src/README.md), [domain-слой](web/src/domain/README.md)                                                     | Держите пользовательские строки в i18n, сохраняйте поведение WCAG и избегайте новых зависимостей от оставшегося compatibility runtime.            |
| Статические исследовательские сайты / SDK | [Workspace frontend](web/README.md), `web/site/`, `web/sdk/`, `api/app/site_publication.py`                                                                             | Генерируемые файлы `api/app/site_assets/derridai-*.js` — результаты сборки; изменяйте их исходники TypeScript/Vue и пересобирайте.                |
| Тесты и CI                                | [Backend tests](tests/README.md), [frontend tests](web/tests/README.md), [contributing](CONTRIBUTING.md)                                                                | Contract-тесты намеренно отделены от широкого backend-прогона; characterization snapshots меняются только при понятных изменениях поведения.      |
| cELF/спецификация или требования          | [SPECIFICATION.md](SPECIFICATION.md), [требования](docs/requirements/README.md)                                                                                         | Сохраняйте нормативные идентификаторы требований и трассируемость; детали реализации не должны молча переопределять семантику cELF.               |

## Структура репозитория

- `api/app/` — FastAPI backend: sources/corpus, cELF read services, GraphQL, realtime, provenance, pipelines, RAG, providers, persistence и jobs.
- `web/src/` — приложение Vue 3: views, components, Pinia stores, routing, API clients, realtime client, domain modules и сжимающийся изолированный legacy compatibility layer.
- `web/sdk/` — framework-neutral TypeScript SDK для загрузки публикаций, локального retrieval, цитирований, аннотаций, provider injection и Research.
- `web/site/` — Vue entrypoint сгенерированного сайта и compatibility adapter для runtime переносимых исследовательских сайтов.
- `booknlp-worker/` — опциональный изолированный BookNLP worker Document Intelligence.
- `tests/` — backend, regression, contract, release-consistency и architecture tests.
- `web/tests/frontend/` — Vitest component/domain tests.
- `web/tests/e2e/` — покрытие Playwright-приложения, Storybook, accessibility и characterization.
- `docs/` — актуальные architecture/domain contracts и исторические release notes.
- `data/` — локальное runtime state; игнорируется Git, кроме placeholders. Не коммитьте содержимое.

## Документация

Начните с документов, описывающих текущее поведение:

- [User Guide](docs/USER_GUIDE.md) — функции и workflows
- [Architecture](docs/ARCHITECTURE.md) — runtime boundaries, authority, persistence и data flow
- [cELF 1.0 specification](SPECIFICATION.md) — нормативная модель и требования соответствия
- [Project context](docs/PROJECT_CONTEXT.md) — научная мотивация и implemented/intended capabilities
- [GraphQL](docs/GRAPHQL.md) — read-only cELF query façade
- [Realtime](docs/REALTIME.md) — WebSocket protocol и resynchronization
- [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) — производный лингвистический анализ и language packs
- [Source ingestion](docs/INGESTION_VALIDATION.md) — безопасность, лимиты ресурсов и extraction fidelity
- [Metadata schemas](docs/METADATA_SCHEMAS.md) — настраиваемые field contracts и model guidance
- [Metadata memory](docs/METADATA_MEMORY.md) — проверенные прецеденты и границы authority
- [FieldAssertion migration](docs/FIELD_ASSERTION_MIGRATION.md) — каноническая модель assertions и работа по совместимости
- [Code readability](docs/CODE_READABILITY.md) — соглашения по именованию, документации, сложной логике и рефакторингу
- [CONTRIBUTING.md](CONTRIBUTING.md) и [AGENTS.md](AGENTS.md) — правила разработки и quality gates

История релизов находится в [CHANGELOG.md](CHANGELOG.md) и `docs/notes/<version>.md`. Версионные заметки — исторические документы, а не текущая архитектура или backlog.

## Лицензия

DerridAI распространяется по лицензии [GNU Affero General Public License v3.0](LICENSE).

Copyright © 2026 Aaron John Schlosser, PhD. В приложении также указано © 2026 The New England Transcendental Club of California.
