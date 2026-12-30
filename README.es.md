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

![Logo de DerridAI](https://repository-images.githubusercontent.com/1336867942/1ef2d928-ee57-480e-addb-5caf6acc1754)

[English](README.md) · [Français](README.fr.md) · [Español](README.es.md) · [Português](README.pt.md) · [Deutsch](README.de.md) · [Italiano](README.it.md) · [Magyar](README.hu.md) · [Русский](README.ru.md) · [हिन्दी](README.hi.md) · [বাংলা](README.bn.md) · [العربية](README.ar.md) · [简体中文](README.zh-CN.md)

DerridAI es un entorno de investigación local-first que preserva la procedencia para construir, revisar, buscar y consultar corpus académicos. Integra ingestión de fuentes, construcción de corpus con revisión humana, enriquecimiento de metadatos vinculado a evidencia, índices vectoriales/de búsqueda derivados y generación aumentada por recuperación (RAG) basada en evidencia dentro de una sola aplicación Docker.

DerridAI también es la implementación de referencia original de **cELF 1.0 — Capta-Enriched Locatable Factum**, una arquitectura de información que preserva la procedencia para investigación documental asistida por IA. La implementación mantiene separadas e inspeccionables la identidad de la fuente, la identidad y revisión del registro, las afirmaciones de metadatos, la evidencia, las afirmaciones generadas y sus vínculos de soporte, en vez de aplanarlas dentro de una base vectorial opaca.

Versión actual: **0.83.0 — Haverhill** ([notas de versión](docs/notes/0.83.0.md)). Este README describe la versión Haverhill.

## Qué hace DerridAI

- **Adquiere e ingiere fuentes heterogéneas.** Cargue PDF, texto plano, RTF, DOCX, imágenes y audio; importe URL y material de Project Gutenberg; o use Corpus Capture para descubrir y adquirir obras mediante adaptadores como Wikidata, Project Gutenberg y Wikisource. La ingestión aplica límites de seguridad y recursos específicos del medio y conserva la procedencia del extractor, herramienta y versión.
- **Construye corpus con flujos adaptados al medio.** Corpus Builder separa registro de la fuente, extracción/transcripción, mapeo de unidades fuente, estructura/segmentación, enriquecimiento, construcción de registros, revisión y publicación. Los controles y coordenadas de evidencia se adaptan al medio en lugar de imponer conceptos de PDF/página a todo. El mismo flujo puede ejecutarse sin interfaz mediante la CLI nativa de corpus, que congela las ligaduras de pipeline por build y escribe un manifiesto de reproducibilidad.
- **Preserva procedencia cELF y autoridad de campos.** Los `FieldAssertion` canónicos distinguen derivación, evaluación, autoridad, estado del valor, confianza, evidencia, actor/modelo, identidad estable del campo y revisión del registro. La confirmación humana no borra la procedencia del modelo ni de procedimientos deterministas.
- **Permite revisar registros con evidencia en contexto.** Los revisores pueden editar texto y metadatos, inspeccionar `SourceSpan` y evidencia de otros registros, comparar revisiones, recorrer mapas semánticos y relaciones, aceptar o rechazar sugerencias y publicar decisiones auditables. Los guardados optimistas mantienen la interfaz ágil mientras se serializan escrituras conflictivas sobre el mismo registro.
- **Usa esquemas de metadatos configurables y precedentes revisados.** Los esquemas definen campos estables, tipos, valores controlados, reglas de evidencia/revisión, pistas POS/NER, alcance del campo, instrucciones al modelo y políticas de recuperación. Los ejemplos revisados se convierten en precedentes acotados y vinculados a evidencia para enriquecimientos posteriores sin sustituir las decisiones canónicas del revisor.
- **Añade Document Intelligence opcional.** Una capa de análisis derivada e independiente del proveedor puede aportar entidades, correferencia, hablantes de citas y relaciones de contenido semántico. Se incluyen pequeños modelos spaCy de inglés y francés, además de LatinCy para el latín académico/clásico; otros paquetes de idioma verificados por digest son gestionados por el administrador, y un worker BookNLP aislado sigue siendo una mejora opcional en inglés. Estas anotaciones siguen siendo análisis reconstruibles, no evidencia de fuente ni autoridad del corpus.
- **Busca en proyecciones derivadas sin confundirlas con el corpus.** ChromaDB almacena proyecciones semánticas/de búsqueda y cachés reconstruibles en modo embebido o servidor HTTP. Hay recuperación densa, léxica y MMR, fusión RRF, filtros, enrutamiento por idioma y reranking acotado con cross-encoder donde corresponde.
- **Ejecuta Research/RAG basado en evidencia.** Research admite recuperación híbrida, reranking, modo de evidencia seleccionada, presupuestos de evidencia, dimensionamiento opcional de la recuperación consciente del tamaño de los Records, generación en streaming y cancelable, renderizado determinista de citas, persistencia de afirmaciones/soportes, validación de afirmaciones, memoria de respuestas/afirmaciones y evaluación por LLM. Las conversaciones de Research se organizan en hilos con inspección de evidencia ligada al turno, acotación explícita de seguimiento y citas MLA 9 deterministas. Los registros con procedencia incompleta se excluyen de la evidencia en vez de tratarlos silenciosamente como soporte válido.
- **Publica sitios de investigación portátiles.** Works puede exportar instantáneas estáticas inmutables con navegación Works/Record, filtros de metadatos, anotaciones locales, búsqueda por palabras clave/semántica/híbrida, vectores listos para el navegador o indexación local con Transformers.js, proveedores de generación configurados por el lector y Research basado en evidencia. Las respuestas generadas vinculan citas inline deterministas con la evidencia correspondiente, y la interfaz publicada tiene su propia entrada Vue sobre el SDK de DerridAI independiente del framework.
- **Inspecciona y configura pipelines de IA.** Pipeline Studio separa el propósito del workflow controlado por el servidor, la familia de estrategias y el efecto académico; expone entradas/salidas tipadas por etapa, cableado resuelto, definiciones y asignaciones versionadas, trazas, métricas de alcance/latencia/complejidad, puertos de ajuste de la recuperación, comparación no persistente y benchmarks con casos fijos. Las etapas de recuperación, memoria, precedentes de metadatos, evidencia de revisión, recuperación, segmentación y enriquecimiento pueden hacerse explícitas mientras las compuertas de procedencia/autoridad siguen siendo restricciones estructurales.
- **Separa los transportes de API por responsabilidad.** REST controla comandos y mutaciones; una fachada GraphQL cELF de solo lectura compone lecturas tipadas; un plano WebSocket autenticado envía notificaciones de operaciones en tiempo real. Los mensajes realtime nunca son estado canónico y los clientes pueden resincronizarse desde REST/GraphQL.
- **Soporta investigación multiusuario controlada.** Los roles integrados Administrator y Researcher, además de roles personalizados seguros para investigadores, se aplican tanto en la UI como en la API. El texto fuente visible al investigador se resume en el límite de la API, los jobs quedan asociados a su propietario y las mutaciones de corpus/sistema reservadas al administrador permanecen inaccesibles.
- **Hace observables las operaciones largas y mantiene las páginas utilizables durante los cambios de datos.** Construcciones de corpus, revisión LLM, RAG, grading, importaciones, trabajo con modelos/paquetes lingüísticos y upserts vectoriales aparecen como operaciones cancelables con instantáneas/historial duraderos y progreso en tiempo real. Las notificaciones de cambio de recurso provocan recargas canónicas sin hacer del estado WebSocket una fuente de verdad, y los espacios de trabajo cargados progresivamente conservan contenido útil, aíslan fallos y descartan respuestas obsoletas.
- **Ofrece una interfaz accesible y multilingüe.** Inglés y francés canadiense son locales de primera clase con paridad de claves obligatoria; la cobertura de README es más amplia. WCAG 2.2 AA, teclado, foco visible, reflow, reducción de movimiento, colores forzados/alto contraste y pruebas de cadenas largas/localización son criterios de aceptación. El Centro de ayuda está orientado a la búsqueda, es sensible a los roles, puede marcarse en favoritos e incluye atajos por tarea, guías de rutas, FAQ de flujos de trabajo y un glosario técnico/en lenguaje claro.
- **Respalda el entorno de investigación.** Backup/restore cubre espacios de trabajo, historial de auditoría, perfiles de proveedores, activos de fuentes, estado de sistema/procedencia y colecciones Chroma con sus embeddings.

## Estado actual de `master`

El resumen siguiente describe la versión Haverhill.

- **Research es ahora un espacio de hilos.** Hilos persistentes agrupados por fecha reemplazan las ejecuciones aisladas; cada turno tiene un único control de inspección con evidencia y afirmaciones ligadas a la procedencia, además de búsqueda dentro del hilo, pines del propietario, exportación, comparación de turnos y acotación explícita de seguimiento. Las respuestas citan de forma determinista en MLA 9 con un Works Cited generado.
- **El anclaje de Research es más estricto.** La intención del usuario prima sobre el alcance inferido, se honra el alcance explícito multi-obra, la evidencia fijada permanece en su preajuste, y el contrato de generación — forma de salida, marcadores de evidencia, trazabilidad de insuficiencias — se valida antes de aceptar una respuesta.
- **La generación es flexible de motor.** Ollama nativo o cualquier endpoint compatible con OpenAI (por ejemplo un servidor Basalt local) puede impulsar la generación con un ajuste neutro de esfuerzo de razonamiento, mientras los embeddings permanecen en Ollama — ahora qwen3-embedding:0.6b por defecto, con bge-m3 como alternativa compatible.
- **Corpus Builder cancela limpiamente y puede ejecutarse sin interfaz.** La cancelación cooperativa alcanza cada pasada de build no acotada, el perfil Document Intelligence « none » se honra, el progreso en vivo nombra la pasada que realmente se ejecuta, y la CLI nativa de corpus produce manifiestos de reproducibilidad a partir de ligaduras de pipeline congeladas.
- **El endurecimiento de memoria y ciclo de vida abarca toda la aplicación.** Los escaneos de Chroma, Research y Response Library están acotados y paginados, los historiales de jobs se cargan bajo demanda, la admisión de sincronización única es atómica, la cancelación es libre de condiciones de carrera, y una auditoría de código en dos pasadas corrigió defectos de corrección y procedencia en todas las áreas fuente.
- **El frontend es router-first y se carga progresivamente.** La navegación gestionada por el router cubre cada espacio de trabajo, la carga progresiva conserva contenido utilizable durante las recargas, la propiedad del estado está acotada al dominio con aislamiento de navegador por cuenta, la invalidación reactiva reemplaza los barridos de DOM, y el runtime heredado queda totalmente retirado.
- **La documentación y las auditorías cerraron el ciclo.** Una revisión documental corrigió contratos obsoletos y registró los requisitos de Research entregados (PRD-RES-020…025), se regeneraron las bases DOM heredadas, se actualizó AGENTS.md y se sincronizó la familia de README en 12 idiomas.

Consulte la [Guía del usuario](docs/USER_GUIDE.md) para la referencia completa de funciones.

## Modelo de trazabilidad cELF

El modelo académico de DerridAI sigue la distinción de cELF entre estado documental/académico autoritativo y proyecciones computacionales reconstruibles. Con trazabilidad completa, la ruta conceptual es:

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

Así, una afirmación generada puede auditarse hacia atrás hasta su soporte, evidencia, revisión de registro, tramo de fuente y documento fuente. Embeddings, rango de recuperación, scores de reranking, cachés, estado de UI y otros valores específicos de una operación permanecen como estado derivado; no se convierten en propiedades intrínsecas del registro fuente.

Consulte [SPECIFICATION.md](SPECIFICATION.md) para la especificación normativa cELF 1.0.

## Arquitectura

Las fronteras de dependencia y autoridad de nivel superior de DerridAI son:

```mermaid
flowchart LR
    Browser["web · aplicación Vue 3 en el navegador"]

    subgraph API["api · FastAPI"]
        REST["REST commands + mutations"]
        GQL["fachada GraphQL de lectura"]
        WS["notificaciones WebSocket"]
        Reads["servicios de lectura cELF"]
        Domains["Corpus · Research · Pipelines · Jobs"]
    end

    Canonical["Estado académico canónico<br/>sources · records · revisions · assertions · evidence"]
    System["Estado durable del servidor<br/>SQLite"]
    Chroma["Proyecciones derivadas/reconstruibles<br/>Chroma + embeddings + caches"]
    Providers["LLM / embedding providers"]
    NLP["Worker document-nlp opcional"]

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

Para los desarrolladores que trabajan dentro de un subsistema, los mapas locales son más específicos que esta visión general:

- [Mapa de la aplicación backend](api/app/README.md)
- [Arquitectura de pruebas del backend](tests/README.md)
- [Pipelines computacionales](api/app/pipelines/README.md)
- [Espacio de trabajo frontend](web/README.md)
- [Mapa de la aplicación frontend](web/src/README.md)
- [Capa de dominio del frontend](web/src/domain/README.md)
- [Componentes frontend](web/src/components/README.md)
- [Clientes API del frontend](web/src/api/README.md)
- [Funcionalidad frontend de Corpus Builder](web/src/features/corpus-builder/README.md)
- [Componentes de Corpus Builder](web/src/components/corpus-builder/README.md)
- [Componentes de Pipeline Studio](web/src/components/pipelines/README.md)
- [Arquitectura de pruebas del frontend](web/tests/README.md)

### Contribuir por área

| Si quieres modificar…                              | Empieza aquí                                                                                                                                                                            |
| -------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Comportamiento backend/dominio                     | [`api/README.md`](api/README.md) → [`api/app/README.md`](api/app/README.md)                                                                                                             |
| Comportamiento de ruta/espacio de trabajo frontend | [`web/README.md`](web/README.md) → [`web/src/README.md`](web/src/README.md)                                                                                                             |
| Componentes UI reutilizables o de Storybook        | [`web/src/components/README.md`](web/src/components/README.md)                                                                                                                          |
| Corpus Builder                                     | [`web/src/features/corpus-builder/README.md`](web/src/features/corpus-builder/README.md) y [`web/src/components/corpus-builder/README.md`](web/src/components/corpus-builder/README.md) |
| Pipeline Studio                                    | [`api/app/pipelines/README.md`](api/app/pipelines/README.md) y [`web/src/components/pipelines/README.md`](web/src/components/pipelines/README.md)                                       |
| Tests / responsabilidad de CI                      | [`tests/README.md`](tests/README.md) y [`web/tests/README.md`](web/tests/README.md)                                                                                                     |

Lea [`docs/CODE_READABILITY.md`](docs/CODE_READABILITY.md) antes de un refactor. Registra las convenciones de nomenclatura, documentación, anidamiento y preservación de la procedencia, además de las principales trampas del código legacy/de estado derivado.

### Servicios de ejecución

- `web` — Vue 3, TypeScript, Pinia, Vue Router, Vite, PDF.js y nginx. Es la aplicación del navegador; hace proxy de `/api/` y consume REST, GraphQL y notificaciones realtime. Storybook es un perfil de desarrollo opcional.
- `api` — Python 3.12, FastAPI, Strawberry GraphQL, cliente ChromaDB, PyMuPDF, sentence-transformers y spaCy. Es el límite autoritativo de aplicación para autenticación, fuentes/corpus, lecturas cELF, procedencia, RAG, pipelines, jobs y estado del sistema.
- `document-nlp` — worker BookNLP opcional y aislado para Document Intelligence en inglés. Recibe texto revisado y acotado; no tiene autoridad sobre el corpus.
- `chroma` — servidor HTTP Chroma opcional. `PersistentClient` embebido sigue siendo el modo predeterminado; ambos modos almacenan proyecciones de búsqueda/vectoriales derivadas.
- `ollama` — servicio Ollama local opcional. DerridAI también puede usar Ollama ya activo en el host o cualquier endpoint compatible con OpenAI configurado.

La pila Compose predeterminada inicia `web` y `api`; los demás servicios son perfiles opcionales o proveedores externos.

### Autoridad y persistencia

DerridAI no considera todos los almacenamientos igualmente autoritativos:

- **Estado académico canónico** — activos/identidad de fuentes, registros y revisiones, afirmaciones de campos, decisiones de revisión, vínculos exactos de evidencia/soporte y estado de publicación.
- **Estado durable del servidor** — autenticación y estado de sistema/procedencia/jobs/pipelines en SQLite bajo `./data`.
- **Estado derivado/reconstruible** — índices Chroma, embeddings, proyecciones de ejemplos de metadatos, scores de recuperación, proyecciones de contenido semántico, salida de Document Intelligence y cachés.
- **Estado del espacio de trabajo del navegador** — preferencias y trabajo no guardado, separado de la autoridad del corpus.

### Separación de transportes

- **REST**: todos los comandos y mutaciones, incluidos uploads, decisiones de revisión, jobs, publicación, administración, backup y restore.
- **GraphQL**: fachada tipada cELF de solo lectura en `POST /api/graphql`; sin raíz Mutation ni Subscription.
- **WebSocket**: plano autenticado de notificaciones en `WS /api/ws/events`; nunca una fuente de verdad.

Para límites de módulos, persistencia y flujo de datos, consulte [Arquitectura](docs/ARCHITECTURE.md), [GraphQL](docs/GRAPHQL.md) y [Realtime](docs/REALTIME.md).

## Inicio rápido

Estos son los pasos compatibles a partir de un checkout limpio.

### 1. Requisitos previos

Instale Git, Docker Engine/Desktop con `docker compose` y un endpoint LLM. La configuración predeterminada espera Ollama en el host.

Modelos predeterminados:

```text
gemma4:e2b
qwen3-embedding:0.6b
```

### 2. Clonar y configurar

```bash
git clone https://github.com/ajschlosser/DerridAI.git
cd DerridAI
cp .env.example .env
```

PowerShell:

```powershell
Copy-Item .env.example .env
```

Con Docker Desktop sobre WSL, defina `HOST_UID` y `HOST_GID` en `.env` usando la salida de `id -u` e `id -g`, para que los archivos SQLite/Chroma montados por bind permanezcan propiedad del usuario del host.

No exporte globalmente en su shell variables de almacenamiento de pruebas de DerridAI como `CHROMA_DATA_ROOT`, `AUTH_DB_PATH`, `SYSTEM_DB_PATH` o `CHROMA_PATH`. Compose interpola las variables exportadas antes de pasar los valores del archivo al contenedor.

### 3. Poner a disposición los modelos configurados

Con Ollama ya ejecutándose en el host:

```bash
ollama pull gemma4:e2b
ollama pull qwen3-embedding:0.6b
```

El `.env.example` predeterminado usa:

```env
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL=gemma4:e2b
OLLAMA_EMBED_MODEL=qwen3-embedding:0.6b
EMBEDDING_PROVIDER=ollama
```

O use el servicio Ollama opcional de Compose:

```bash
docker compose --profile ollama up -d ollama
docker compose exec ollama ollama pull gemma4:e2b
docker compose exec ollama ollama pull qwen3-embedding:0.6b
```

Después configure `OLLAMA_BASE_URL=http://ollama:11434` en `.env`.

La generación (chat) y los embeddings son independientes. Ollama sigue siendo el motor de generación predeterminado (`OLLAMA_MODEL`) y el proveedor de embeddings predeterminado (`OLLAMA_EMBED_MODEL`). Para generar con cualquier servidor compatible con OpenAI en su lugar — por ejemplo un endpoint [Basalt](https://github.com/jesdga95/basalt) local — configure `OPENAI_COMPAT_BASE_URL` y `OPENAI_COMPAT_MODEL` (el `.env.example` incluido documenta el valor predeterminado de la pasarela ejecutada en el host) y seleccione un perfil de proveedor compatible con OpenAI, mientras los embeddings permanecen en Ollama. `LLM_REASONING_EFFORT=none` (el valor predeterminado) suprime el razonamiento activado de forma predeterminada en los motores que piensan de forma predeterminada, manteniendo la salida académica estructurada determinista y barata.

### 4. Iniciar DerridAI

```bash
docker compose config --quiet
docker compose up -d --build
```

Endpoints predeterminados:

- Aplicación: <http://localhost:8181>
- API: <http://127.0.0.1:8000>
- Documentación OpenAPI: <http://127.0.0.1:8000/docs>

En el primer inicio, cree la cuenta inicial de administrador en el navegador. No se incluyen credenciales predeterminadas.

### 5. Verificar la instalación

```bash
docker compose ps
curl -fsS http://127.0.0.1:8000/api/live
```

La respuesta de liveness debe incluir `"ok": true`, la versión de la aplicación y, cuando esté disponible, el commit Git integrado.

Para un diagnóstico más amplio:

```bash
./scripts/diagnose.sh
```

PowerShell:

```powershell
.\scripts\diagnose.ps1
```

### 6. Servicios opcionales

```bash
# Ollama local
docker compose --profile ollama up -d ollama

# Servidor HTTP Chroma (después configure CHROMA_MODE=http)
docker compose --profile chroma up -d chroma

# Mejora inglesa de Document Intelligence con BookNLP
docker compose --profile document-nlp up -d document-nlp

# Superficie de desarrollo Storybook
docker compose --profile dev up storybook
```

Consulte [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) antes de habilitar o instalar paquetes de idioma NLP.

### 7. Detener o reconstruir

```bash
docker compose down

# después de actualizar el repositorio
docker compose down
docker compose up -d --build
```

Si una versión anterior dejó archivos propiedad de root dentro de `data/`, ejecute `./scripts/fix-data-permissions.sh` en sistemas Unix-like compatibles.

## Desarrollo

CI usa Python 3.12 y Node 22.

Entorno backend/tests:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install -r api/requirements-dev.txt
```

Entorno frontend:

```bash
cd web
npm ci --no-audit --no-fund
npx playwright install chromium
cd ..
```

Controles locales rápidos:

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

Use `npm run format:repo` desde `web/` para formatear todos los archivos fuente, de configuración y de documentación compatibles con Prettier en el repositorio. Los snapshots HTML del DOM legacy generados se excluyen intencionalmente.

Para un control local sensible a los cambios, ejecute `scripts/preflight.sh` desde la raíz del repositorio después de instalar ambos entornos. Selecciona las comprobaciones a partir del diff y verifica que la rama no esté atrasada respecto de `origin/master`; las suites del navegador siguen siendo responsabilidad de CI.

Para cobertura del navegador, Storybook, paridad con CI y reglas de contribución, consulte [CONTRIBUTING.md](CONTRIBUTING.md).

## Elegir un área de contribución

Empiece por el mapa arquitectónico más estrecho para la parte que pretende modificar. Esto evita aprender todo el repositorio antes de hacer una contribución enfocada.

| Área de cambio                          | Empieza aquí                                                                                                                                                                        | Límite importante / trampa común                                                                                                                                                        |
| --------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Ingestión y extracción de fuentes       | [Mapa backend](api/app/README.md), [seguridad de la ingestión](docs/INGESTION_VALIDATION.md)                                                                                        | Trate cada fuente como datos inertes y no confiables; conserve los localizadores específicos del medio y la procedencia del extractor.                                                  |
| Corpus Builder y revisión               | [Mapa de la aplicación backend](api/app/README.md), [funcionalidad frontend](web/src/features/corpus-builder/README.md), [componentes](web/src/components/corpus-builder/README.md) | `corpus/corpus_builder.py` y `PdfCorpusBuilder.vue` son propietarios de la orquestación/compatibilidad, no el hogar predeterminado de nueva lógica de dominio.                          |
| Metadatos, afirmaciones y evidencia     | [Esquemas de metadatos](docs/METADATA_SCHEMAS.md), [Metadata Memory](docs/METADATA_MEMORY.md), [contexto del proyecto](docs/PROJECT_CONTEXT.md)                                     | Mantenga separados derivación, evaluación, autoridad, estado del valor, revisión y evidencia; no los aplate en un solo valor o indicador.                                               |
| Research, recuperación y pipelines      | [Pipeline backend](api/app/pipelines/README.md), [Pipeline UI](web/src/components/pipelines/README.md), [arquitectura](docs/ARCHITECTURE.md)                                        | Los scores de recuperación y los índices son estado derivado. La vinculación exacta de evidencia/soporte es estado académico determinista.                                              |
| REST, GraphQL o tiempo real             | [Mapa backend](api/README.md), [clientes API frontend](web/src/api/README.md), [GraphQL](docs/GRAPHQL.md), [tiempo real](docs/REALTIME.md)                                          | REST controla las mutaciones; GraphQL es de solo lectura; los mensajes WebSocket señalan cambios y deben seguirse de lecturas canónicas.                                                |
| UI o estado frontend                    | [Espacio de trabajo frontend](web/README.md), [mapa de la aplicación](web/src/README.md), [capa de dominio](web/src/domain/README.md)                                               | Conserve las cadenas visibles en i18n, preserve el comportamiento WCAG y evite nuevas dependencias del runtime de compatibilidad restante.                                              |
| Sitios de investigación estáticos / SDK | [Espacio de trabajo frontend](web/README.md), `web/site/`, `web/sdk/`, `api/app/site_publication.py`                                                                                | Los archivos generados `api/app/site_assets/derridai-*.js` son salidas de build; modifique sus fuentes TypeScript/Vue y regenérelos.                                                    |
| Tests y CI                              | [Tests backend](tests/README.md), [pruebas frontend](web/tests/README.md), [contribución](CONTRIBUTING.md)                                                                          | Las pruebas de contrato están intencionalmente separadas de la ejecución amplia del backend; los snapshots de caracterización solo cambian para cambios de comportamiento comprendidos. |
| cELF/especificación o requisitos        | [SPECIFICATION.md](SPECIFICATION.md), [requisitos](docs/requirements/README.md)                                                                                                     | Conserve los identificadores normativos de requisitos y la trazabilidad; el detalle de implementación no debe redefinir silenciosamente la semántica cELF.                              |

## Mapa del repositorio

- `api/app/` — backend FastAPI: workflows fuente/corpus, servicios de lectura cELF, GraphQL, realtime, procedencia, pipelines, RAG, proveedores, persistencia y jobs.
- `web/src/` — aplicación Vue 3: vistas, componentes, stores Pinia, router, clientes API, cliente realtime, módulos de dominio y la capa de compatibilidad legacy aislada y cada vez más reducida.
- `web/sdk/` — SDK TypeScript independiente del framework para carga de publicaciones, recuperación local, citas, anotaciones, inyección de proveedores y Research.
- `web/site/` — entrada Vue del sitio generado y adaptador de compatibilidad para el runtime de sitios de investigación portátiles.
- `booknlp-worker/` — worker BookNLP opcional y aislado para Document Intelligence.
- `tests/` — pruebas de backend, regresión, contratos, consistencia de versión y arquitectura.
- `web/tests/frontend/` — pruebas Vitest de componentes/dominio.
- `web/tests/e2e/` — cobertura Playwright de la aplicación, Storybook, accesibilidad y caracterización.
- `docs/` — contratos actuales de arquitectura/dominio y notas históricas de versión.
- `data/` — estado local de ejecución; ignorado por Git salvo placeholders. Nunca confirme su contenido.

## Documentación

Empiece por los documentos que describen el comportamiento actual:

- [Guía del usuario](docs/USER_GUIDE.md) — funciones y flujos de trabajo
- [Arquitectura](docs/ARCHITECTURE.md) — límites de ejecución, autoridad, persistencia y flujo de datos
- [Especificación cELF 1.0](SPECIFICATION.md) — modelo normativo y requisitos de conformidad
- [Contexto del proyecto](docs/PROJECT_CONTEXT.md) — justificación académica y capacidades implementadas/intencionadas
- [GraphQL](docs/GRAPHQL.md) — fachada de consultas cELF de solo lectura
- [Realtime](docs/REALTIME.md) — protocolo de notificaciones WebSocket y resincronización
- [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) — análisis lingüístico derivado y paquetes de idioma
- [Ingestión de fuentes](docs/INGESTION_VALIDATION.md) — seguridad, límites de recursos y fidelidad de extracción
- [Esquemas de metadatos](docs/METADATA_SCHEMAS.md) — contratos configurables de campos y orientaciones al modelo
- [Memoria de metadatos](docs/METADATA_MEMORY.md) — precedentes revisados y límites de autoridad
- [Migración FieldAssertion](docs/FIELD_ASSERTION_MIGRATION.md) — modelo canónico de afirmaciones y trabajo de compatibilidad
- [Legibilidad del código](docs/CODE_READABILITY.md) — convenciones de nomenclatura, documentación, lógica compleja y refactorización
- [CONTRIBUTING.md](CONTRIBUTING.md) y [AGENTS.md](AGENTS.md) — reglas de desarrollo y controles de calidad

El historial de versiones está en [CHANGELOG.md](CHANGELOG.md) y `docs/notes/<version>.md`. Las notas de versión específicas de una versión son registros históricos, no documentos de arquitectura actual ni backlog.

## Licencia

DerridAI se distribuye bajo la [GNU Affero General Public License v3.0](LICENSE).

Copyright © 2026 Aaron John Schlosser, PhD. La aplicación también muestra © 2026 The New England Transcendental Club of California.
