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

![شعار DerridAI](https://repository-images.githubusercontent.com/1336867942/1ef2d928-ee57-480e-addb-5caf6acc1754)

[English](README.md) · [Français](README.fr.md) · [Español](README.es.md) · [Português](README.pt.md) · [Deutsch](README.de.md) · [Italiano](README.it.md) · [Magyar](README.hu.md) · [Русский](README.ru.md) · [हिन्दी](README.hi.md) · [বাংলা](README.bn.md) · [العربية](README.ar.md) · [简体中文](README.zh-CN.md)

DerridAI بيئة بحث محلية أولاً وتحافظ على المصدرية (provenance)، مخصّصة لبناء المدوّنات البحثية ومراجعتها والبحث فيها والاستعلام عنها. يجمع التطبيق في حاوية Docker واحدة بين استيعاب المصادر، وبناء corpus بمراجعة بشرية، وإثراء metadata مرتبط بالأدلة، وفهارس بحث/متجهات مشتقة، وخط توليد معزّز بالاسترجاع (RAG) قائم على الأدلة.

DerridAI هو أيضاً التطبيق المرجعي الأصلي لمعيار **cELF 1.0 — Capta-Enriched Locatable Factum**، وهو بنية معلومات تحفظ المصدرية للبحث الوثائقي المدعوم بالذكاء الاصطناعي. يحافظ التطبيق على هوية المصدر، وهوية السجل ومراجعته، وادعاءات metadata، والأدلة، والادعاءات المولدة وروابط الدعم ككيانات منفصلة قابلة للتدقيق، بدلاً من تسطيحها داخل مخزن متجهي مبهم.

الإصدار الحالي: **0.83.0 — Haverhill** ([ملاحظات الإصدار](docs/notes/0.83.0.md)). يصف هذا README إصدار Haverhill.

## ما الذي يفعله DerridAI؟

- **اكتساب مصادر غير متجانسة واستيعابها.** يدعم رفع PDF والنص العادي وRTF وDOCX والصور والصوت، واستيراد URL ومحتوى Project Gutenberg، أو استخدام Corpus Capture لاكتشاف الأعمال واكتسابها عبر موائمات مزوّدين مثل Wikidata وProject Gutenberg وWikisource. يطبق الاستيعاب حدود أمان وموارد مناسبة لنوع الوسيط ويحفظ provenance الخاصة بأداة الاستخراج وإصدارها.
- **بناء corpus وفقاً لنوع الوسيط.** يفصل Corpus Builder بين تسجيل المصدر، والاستخراج/النسخ، وربط source units، والبنية/التقسيم، والإثراء، وبناء السجلات، والمراجعة، والنشر. تتكيف عناصر التحكم وإحداثيات الدليل مع الوسيط بدلاً من فرض مفاهيم PDF/الصفحات على كل المصادر. ويمكن تشغيل سير العمل نفسه بدون واجهة (headless) عبر CLI corpus الأصلية، التي تجمّد ربط خطوط الأنابيب (pipeline) لكل عملية بناء وتكتب بيانًا بإعادة الإنتاج.
- **حفظ provenance الخاصة بـ cELF وسلطة الحقول.** تميز سجلات `FieldAssertion` القياسية بين طريقة الاشتقاق، ونتيجة التقييم، والسلطة، وحالة القيمة، والثقة، والدليل، والفاعل/النموذج، وهوية الحقل الثابتة، ومراجعة السجل. لا يمحو التأكيد البشري provenance النموذج أو الإجراء الحتمي.
- **مراجعة السجلات مع إبقاء الأدلة في سياقها.** يستطيع المراجع تعديل النص وmetadata، وفحص `SourceSpan` والأدلة من سجلات أخرى، ومقارنة المراجعات، والتنقل في الخرائط الدلالية والعلاقات، وقبول الاقتراحات أو رفضها، ثم النشر بقرارات قابلة للتدقيق. تستخدم الواجهة حفظاً متفائلاً سريعاً مع تسلسل الكتابات المتعارضة على السجل نفسه.
- **استخدام metadata schemas قابلة للتهيئة وسوابق مراجعة.** تحدد schemas الحقول الثابتة، والأنواع، والقيم المضبوطة، وقواعد الأدلة/المراجعة، وتلميحات POS/NER، ونطاق الحقل، وتعليمات النموذج وسياسة retrieval. تتحول الأمثلة التي راجعها الإنسان إلى سوابق محدودة ومرتبطة بالأدلة للإثراء اللاحق دون أن تستبدل قرارات المراجع القياسية.
- **إضافة Document Intelligence اختيارية.** يمكن لطبقة تحليل مشتقة ومحايدة تجاه المزوّد أن تضيف الكيانات، وcoreference، ومعلومات quotation-speaker، وعلاقات المحتوى الدلالي. تُتَّح مع حزم spaCy صغيرة للإنجليزية والفرنسية بالإضافة إلى LatinCy للأكاديمية/اللاتينية الكلاسيكية؛ أما حزم اللغات الأخرى الموثقة بـ digest فيديرها المسؤول، ويبقى worker معزول من BookNLP تحسيناً اختيارياً للإنجليزية. تبقى هذه التعليقات تحليلاً قابلاً لإعادة البناء، وليست دليلاً مصدرياً أو سلطة على corpus.
- **البحث في projections مشتقة من دون الخلط بينها وبين corpus.** يخزن ChromaDB إسقاطات بحث/دلالة وذاكرات مؤقتة قابلة لإعادة البناء في وضع embedded أو HTTP server. تتوفر آليات dense وlexical وMMR retrieval وreciprocal-rank fusion والفلاتر وتوجيه اللغة وbounded cross-encoder reranking عند الحاجة.
- **تشغيل Research/RAG قائم على الأدلة.** يدعم Research الاسترجاع الهجين، وreranking، ووضع الأدلة المختارة، وميزانيات الأدلة، وحجماً استرجاعية اختيارية واعية بحجم Record، والتوليد المتدفق القابل للإلغاء، وعرض الاستشهادات بصورة حتمية، وحفظ claim/support، والتحقق من claims، وذاكرة الاستجابات/الادعاءات، وLLM grading. تُنظَّم محادثات Research على شكل خيوط مع فحص أدلة مرتبط بكل دور، وتحديد صريح لنطاق المتابعات، واستشهادات MLA 9 حتمية. تُستبعد السجلات ناقصة provenance من الأدلة بدلاً من معاملتها بصمت كدعم صالح.
- **نشر مواقع بحثية قابلة للنقل.** يمكن لـ Works تصدير لقطات ثابتة غير قابلة للتغيير مع تصفح Works/Record، وفلاتر metadata، وتعليقات محلية، وبحث keyword/semantic/hybrid، ومتجهات جاهزة للمتصفح أو فهرسة Transformers.js محلية، ومزوّدي توليد يضبطهم القارئ، وResearch قائم على الأدلة. تربط الإجابات المولدة استشهادات inline حتمية بالدليل المقابل، ولكل واجهة منشورة نقطة دخول Vue خاصة بها فوق DerridAI SDK المحايد تجاه الأطر.
- **فحص AI pipelines وتهيئتها.** يفصل Pipeline Studio بين غرض سير العمل الذي يملكه الخادم، وعائلة الاستراتيجية، والأثر البحثي؛ ويعرض مدخلات/مخرجات typed على مستوى المراحل، وwiring محلولاً، وتعريفات وassignments ذات إصدارات، وtraces، ومقاييس للنطاق/latency/التعقيد، ومنافذ ضبط لـ retrieval، ومقارنات غير دائمة، وbenchmarks بحالات ثابتة. يمكن جعل مراحل retrieval والذاكرة وmetadata precedents وأدلة المراجع وrecovery وsegmentation وenrichment صريحة، مع بقاء حواجز provenance/authority قيوداً بنيوية.
- **فصل وسائل نقل API بحسب المسؤولية.** تتولى REST الأوامر وmutations؛ وتوفر واجهة GraphQL متوافقة مع cELF وللقراءة فقط استعلامات typed؛ ويرسل WebSocket موثّق إشعارات العمليات في الوقت الحقيقي. رسائل realtime ليست أبداً حالة قياسية، ويمكن للعميل إعادة المزامنة عبر REST/GraphQL.
- **دعم بحث متعدد المستخدمين بضوابط واضحة.** تُفرض أدوار Administrator وResearcher المدمجة والأدوار المخصصة الآمنة للباحثين في UI وAPI معاً. يُلخَّص نص المصدر الظاهر للباحث على حدود API، وتكون jobs مقيدة بمالكها، ولا تتاح تعديلات corpus/system الإدارية لغير المسؤولين.
- **إبقاء العمليات الطويلة قابلة للمراقبة والصفحات قابلة للاستخدام أثناء تغير البيانات.** تظهر عمليات بناء corpus، ومراجعة LLM، وRAG، وgrading، والاستيراد، والعمل على النماذج/حزم اللغات، وvector upserts كعمليات قابلة للإلغاء مع snapshots/history دائمة وتقدم realtime. تستدعي إشعارات تغيير الموارد إعادة جلب قياسية (canonical refetch) من دون جعل حالة WebSocket مرجعية، وتحافظ مساحات العمل المحملة تدريجياً على محتوى مفيد، وتعزل الأخطاء، وترفض الردود القديمة.
- **واجهة ميسّرة ومتعددة اللغات.** الإنجليزية والفرنسية الكندية هما واجهتا اللغة الأساسيتان مع فرض تطابق المفاتيح؛ وتتوفر README بلغات أكثر. تشمل معايير الإصدار WCAG 2.2 AA، ولوحة المفاتيح، والتركيز المرئي، وreflow، وتقليل الحركة، وforced colors/high contrast، واختبارات السلاسل الطويلة والترجمة. Help Center القائم على البحث أولاً وواعٍ بالأدوار وقابل للإشارة المرجعية يشمل اختصارات حسب المهمة وإرشادات المسارات وأسئلة شائعة لسير العمل ومسرداً بصياغة تقنية وأخرى مبسطة.
- **نسخ بيئة البحث احتياطياً.** يشمل backup/restore مساحات العمل، وسجل التدقيق، وملفات تعريف المزوّدين، وأصول المصادر، وحالة النظام/provenance، ومجموعات Chroma مع embeddings.

## الحالة الحالية لفرع `master`

يلخّص القسم التالي إصدار Haverhill.

- **أصبح Research مساحة خيوط.** خيوط دائمة مجموعة حسب التاريخ تحل محل عمليات التشغيل المعزولة؛ لكل دور عنصر فحص واحد مع أدلة وادعاءات مرتبطة بالمصدر، بالإضافة إلى البحث داخل الخيط، ودبابيس المالك، والتصدير، ومقارنة الأدوار، وتحديد صريح لنطاق المتابعات. تستشهد الإجابات بصورة حتمية بأسلوب MLA 9 مع قائمة Works Cited مولّدة.
- **توطيد Research صار أكثر صرامة.** نية المستخدم تتقدم على النطاق المستنتج، والنطاق الصريح متعدد الأعمال يحترم، والأدلة المثبتة تبقى داخل إعدادها المسبق، وعقد التوليد — شكل الإخراج، وعلامات الأدلة، وتتبّع حالات عدم الاكتفاء — يُتحقق منه قبل قبول أي إجابة.
- **التوليد مرن من حيث المحرك.** يمكن لـ Ollama الأصلي أو أي نقطة نهاية متوافقة مع OpenAI (مثل خادم Basalt محلي) قيادة التوليد مع إعداد محايد لجهد الاستدلال، بينما تبقى embeddings على Ollama — أصبح qwen3-embedding:0.6b هو الافتراضي الآن، مع bge-m3 خيارًا بديلاً متوافقًا.
- **Corpus Builder يُلغى بنظافة ويمكن تشغيله بدون واجهة.** الإلغاء التعاوني يبلغ كل عملية بناء غير محدودة، وملف Document Intelligence المضبوط على "none" يحترم، والتقدم المباشر يسمي العملية التي تعمل فعليًا، وCLI corpus الأصلية تُنتج بيانات إعادة الإنتاج من ربط خطوط أنابيب مجمّدة.
- **تقوية الذاكرة ودورة الحياة تشمل التطبيق كله.** عمليات فحص Chroma وResearch وResponse Library محدودة ومقسّمة إلى صفحات، وسجلات المهام تُحمَّل عند الطلب، وقبول المزامنة المفردة ذري، والإلغاء خالٍ من سباقات الحالة، وتدقيق شيفرة على مرحلتين أصلح عيوب الصحة والمصدر في جميع مناطق المصدر.
- **الواجهة الأمامية router-first وتُحمَّل تدريجيًا.** التنقل المملوك للموجّه يغطي كل مساحة عمل، والتحميل التدريجي يحافظ على محتوى قابل للاستخدام أثناء التحديثات، وملكية الحالة محصورة بالنطاق مع عزل متصفح لكل حساب، والإبطال التفاعلي يستبدل عمليات مسح DOM، وruntime القديم أُزيل بالكامل.
- **الوثائق والتدقيقات أغلقت الدورة.** صححت مراجعة الوثائق العقود القديمة وسجلت متطلبات Research المسلّمة (PRD-RES-020…025)، وأُعيد توليد قواعد DOM القديمة، وحُدِّث AGENTS.md، وتزامنت عائلة README باللغات الـ12.

للمرجع الكامل للميزات راجع [دليل المستخدم](docs/USER_GUIDE.md).

## نموذج التتبّع في cELF

يتبع نموذج البيانات البحثي في DerridAI تمييز cELF بين الحالة الوثائقية/البحثية ذات السلطة وبين الإسقاطات الحسابية القابلة لإعادة البناء. عند التتبّع الكامل يكون المسار المفاهيمي:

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

وهذا يسمح بتدقيق الادعاء المولد رجوعاً إلى support والدليل ومراجعة السجل وsource span ثم source document. أما embeddings وretrieval rank وreranker scores وcaches وحالة UI وغيرها من القيم الخاصة بالعملية فتبقى حالة مشتقة، ولا تصبح خصائص ذاتية للسجل المصدر.

راجع [SPECIFICATION.md](SPECIFICATION.md) للاطلاع على مواصفة cELF 1.0 المعيارية.

## البنية

حدود التبعية والسلطة على المستوى الأعلى في DerridAI هي:

```mermaid
flowchart LR
    Browser["web · تطبيق Vue 3 في المتصفح"]

    subgraph API["api · FastAPI"]
        REST["أوامر REST وmutations"]
        GQL["واجهة قراءة GraphQL"]
        WS["إشعارات WebSocket"]
        Reads["خدمات قراءة cELF"]
        Domains["Corpus · Research · Pipelines · Jobs"]
    end

    Canonical["الحالة البحثية القياسية<br/>المصادر · السجلات · المراجعات · الادعاءات · الأدلة"]
    System["حالة الخادم الدائمة<br/>SQLite"]
    Chroma["إسقاطات مشتقة/قابلة لإعادة البناء<br/>Chroma + embeddings + caches"]
    Providers["مزوّدو LLM / embeddings"]
    NLP["worker document-nlp اختياري"]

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

أما الخرائط المحلية للمطورين العاملين داخل نظام فرعي فهي أكثر تحديداً من هذه النظرة العامة:

- [خريطة تطبيق backend](api/app/README.md)
- [بنية اختبارات backend](tests/README.md)
- [الـ pipelines الحسابية](api/app/pipelines/README.md)
- [مساحة عمل frontend](web/README.md)
- [خريطة تطبيق frontend](web/src/README.md)
- [طبقة domain في frontend](web/src/domain/README.md)
- [مكونات frontend](web/src/components/README.md)
- [عملاء API في frontend](web/src/api/README.md)
- [ميزة Corpus Builder في frontend](web/src/features/corpus-builder/README.md)
- [مكونات Corpus Builder](web/src/components/corpus-builder/README.md)
- [مكونات Pipeline Studio](web/src/components/pipelines/README.md)
- [بنية اختبارات frontend](web/tests/README.md)

### المساهمة حسب المجال

| إذا كنت تريد تغيير…                           | ابدأ من هنا                                                                                                                                                                            |
| --------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| سلوك backend/domain                           | [`api/README.md`](api/README.md) → [`api/app/README.md`](api/app/README.md)                                                                                                            |
| سلوك المسارات/workspace في frontend           | [`web/README.md`](web/README.md) → [`web/src/README.md`](web/src/README.md)                                                                                                            |
| مكونات UI أو Storybook قابلة لإعادة الاستخدام | [`web/src/components/README.md`](web/src/components/README.md)                                                                                                                         |
| Corpus Builder                                | [`web/src/features/corpus-builder/README.md`](web/src/features/corpus-builder/README.md) و[`web/src/components/corpus-builder/README.md`](web/src/components/corpus-builder/README.md) |
| Pipeline Studio                               | [`api/app/pipelines/README.md`](api/app/pipelines/README.md) و[`web/src/components/pipelines/README.md`](web/src/components/pipelines/README.md)                                       |
| الاختبارات / ملكية CI                         | [`tests/README.md`](tests/README.md) و[`web/tests/README.md`](web/tests/README.md)                                                                                                     |

اقرأ [`docs/CODE_READABILITY.md`](docs/CODE_READABILITY.md) قبل أي refactor. يسجل اصطلاحات التسمية والتوثيق والتداخل والحفاظ على provenance، فضلاً عن الفخاخ الرئيسية في كود legacy/derived-state.

### خدمات التشغيل

- `web` — Vue 3 وTypeScript وPinia وVue Router وVite وPDF.js وnginx. تطبيق المتصفح؛ يعمل proxy لـ `/api/` ويستهلك REST وGraphQL وإشعارات realtime. Storybook ملف تطوير اختياري.
- `api` — Python 3.12 وFastAPI وStrawberry GraphQL وChromaDB client وPyMuPDF وsentence-transformers وspaCy. الحد التطبيقي ذو السلطة للمصادقة وعمليات المصادر/corpus وcELF reads وprovenance وRAG وpipelines وjobs وحالة النظام.
- `document-nlp` — worker BookNLP اختياري ومعزول لـ Document Intelligence باللغة الإنجليزية. يستقبل نصاً محدوداً ومراجعاً ولا يملك سلطة على corpus.
- `chroma` — خادم HTTP Chroma اختياري. يبقى `PersistentClient` المضمن هو الافتراضي؛ ويخزن الوضعان projections بحث/متجهات مشتقة.
- `ollama` — خدمة Ollama محلية اختيارية. يمكن لـ DerridAI استخدام Ollama العامل مسبقاً على المضيف أو أي endpoint متوافق مع OpenAI.

تبدأ مجموعة Compose الافتراضية خدمتي `web` و`api`؛ أما بقية الخدمات فملفات اختيارية أو مزوّدون خارجيون.

### السلطة والاستمرارية

لا يعامل DerridAI جميع المخازن على أنها متساوية في السلطة:

- **الحالة البحثية القياسية** — أصول المصادر وهويتها، والسجلات ومراجعاتها، وfield assertions، وقرارات المراجعة، وروابط evidence/support الدقيقة، وحالة النشر.
- **حالة الخادم الدائمة** — المصادقة وحالة system/provenance/job/pipeline في SQLite تحت `./data`.
- **الحالة المشتقة القابلة لإعادة البناء** — فهارس Chroma، وembeddings، وإسقاطات metadata examples، وretrieval scores، وإسقاطات المحتوى الدلالي، ومخرجات Document Intelligence، وcaches.
- **حالة workspace في المتصفح** — التفضيلات المحلية والعمل غير المحفوظ، منفصلان عن سلطة corpus.

### فصل وسائل النقل

- **REST**: جميع الأوامر وmutations، بما في ذلك uploads وقرارات المراجعة وjobs والنشر والإدارة وbackup وrestore.
- **GraphQL**: واجهة typed للقراءة فقط ومتوافقة مع cELF على `POST /api/graphql`؛ لا توجد Mutation أو Subscription root.
- **WebSocket**: قناة إشعارات realtime موثّقة على `WS /api/ws/events`؛ ليست أبداً source of truth.

لملكية الوحدات التفصيلية وحدود الاستمرارية وتدفق البيانات راجع [Architecture](docs/ARCHITECTURE.md) و[GraphQL](docs/GRAPHQL.md) و[Realtime](docs/REALTIME.md).

## البدء

هذه هي الخطوات المدعومة من نسخة checkout نظيفة.

### 1. المتطلبات

ثبّت Git وDocker Engine/Desktop مع أمر `docker compose`، ووفّر LLM endpoint. تتوقع الإعدادات الافتراضية Ollama على المضيف.

النماذج الافتراضية:

```text
gemma4:e2b
qwen3-embedding:0.6b
```

### 2. الاستنساخ والإعداد

```bash
git clone https://github.com/ajschlosser/DerridAI.git
cd DerridAI
cp .env.example .env
```

PowerShell:

```powershell
Copy-Item .env.example .env
```

عند استخدام Docker Desktop مع WSL، اضبط `HOST_UID` و`HOST_GID` في `.env` إلى ناتج `id -u` و`id -g`، لكي تبقى ملفات SQLite/Chroma المرتبطة عبر bind mount مملوكة لمستخدم المضيف.

لا تصدّر متغيرات تخزين الاختبارات مثل `CHROMA_DATA_ROOT` و`AUTH_DB_PATH` و`SYSTEM_DB_PATH` و`CHROMA_PATH` على مستوى shell؛ لأن Compose يفسر المتغيرات المصدّرة قبل تمرير القيم من الملف إلى الحاوية.

### 3. تجهيز النماذج

إذا كان Ollama يعمل مسبقاً على المضيف:

```bash
ollama pull gemma4:e2b
ollama pull qwen3-embedding:0.6b
```

القيم الافتراضية في `.env.example`:

```env
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL=gemma4:e2b
OLLAMA_EMBED_MODEL=qwen3-embedding:0.6b
EMBEDDING_PROVIDER=ollama
```

أو استخدم خدمة Ollama الاختيارية في Compose:

```bash
docker compose --profile ollama up -d ollama
docker compose exec ollama ollama pull gemma4:e2b
docker compose exec ollama ollama pull qwen3-embedding:0.6b
```

ثم اضبط `OLLAMA_BASE_URL=http://ollama:11434` في `.env`.

التوليد (chat) وembeddings مستقلان. يبقى Ollama محرك التوليد الافتراضي (`OLLAMA_MODEL`) ومزوّد embeddings الافتراضي (`OLLAMA_EMBED_MODEL`). للتوليد عبر أي خادم متوافق مع OpenAI — مثلاً endpoint محلي لـ [Basalt](https://github.com/jesdga95/basalt) — اضبط `OPENAI_COMPAT_BASE_URL` و`OPENAI_COMPAT_MODEL` (توثق `.env.example` المرفقة القيمة الافتراضية لبوابة تعمل على المضيف) واختر profile لمزوّد متوافق مع OpenAI، بينما تبقى embeddings على Ollama. يضبط `LLM_REASONING_EFFORT=none` (الافتراضي) التفكير المفعّل افتراضياً في المحركات التي تفكر افتراضياً، مما يُبقي المخرجات البحثية المنظمة حتمية ومنخفضة التكلفة.

### 4. تشغيل DerridAI

```bash
docker compose config --quiet
docker compose up -d --build
```

العناوين الافتراضية:

- التطبيق: <http://localhost:8181>
- API: <http://127.0.0.1:8000>
- وثائق OpenAPI: <http://127.0.0.1:8000/docs>

عند التشغيل الأول أنشئ حساب المسؤول الأول في المتصفح. لا توجد بيانات دخول افتراضية مرفقة.

### 5. التحقق من التثبيت

```bash
docker compose ps
curl -fsS http://127.0.0.1:8000/api/live
```

يجب أن تتضمن استجابة liveness القيمة `"ok": true` وإصدار التطبيق وGit commit المضمّن عند توفره.

للتشخيص الأوسع:

```bash
./scripts/diagnose.sh
```

PowerShell:

```powershell
.\scripts\diagnose.ps1
```

### 6. الخدمات الاختيارية

```bash
# Ollama محلي
docker compose --profile ollama up -d ollama

# خادم Chroma عبر HTTP (ثم اضبط CHROMA_MODE=http)
docker compose --profile chroma up -d chroma

# تحسين BookNLP الإنجليزي لـ Document Intelligence
docker compose --profile document-nlp up -d document-nlp

# بيئة تطوير Storybook
docker compose --profile dev up storybook
```

راجع [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) قبل تفعيل أو تثبيت حزم NLP.

### 7. الإيقاف أو إعادة البناء

```bash
docker compose down

# بعد سحب التحديثات
docker compose down
docker compose up -d --build
```

إذا ترك إصدار قديم ملفات مملوكة لـ root تحت `data/`، شغّل `./scripts/fix-data-permissions.sh` على نظام Unix مدعوم.

## إعداد التطوير

تستخدم CI إصدار Python 3.12 وNode 22.

بيئة backend/tests:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install -r api/requirements-dev.txt
```

بيئة frontend:

```bash
cd web
npm ci --no-audit --no-fund
npx playwright install chromium
cd ..
```

اختبارات الجودة المحلية السريعة:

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

استخدم `npm run format:repo` من `web/` لتنسيق كل ملفات المصدر والإعدادات والوثائق التي يدعمها Prettier. تُستثنى لقطات legacy DOM HTML المولدة عمداً.

ولاحقة محلية مدركة للتغييرات، شغّل `scripts/preflight.sh` من جذر المستودع بعد تثبيت البيئتين. يختار الفحوصات من الـ diff ويتحقق من أن الفرع ليس متأخراً عن `origin/master`؛ تبقى مجموعات المتصفح مسؤولية CI.

للتغطية عبر المتصفح وStorybook والتوافق مع CI وقواعد المساهمة راجع [CONTRIBUTING.md](CONTRIBUTING.md).

## اختر مجال المساهمة

ابدأ بأضيق خريطة بنيوية للجزء الذي تعتزم تغييره. هذا يجنبك تعلم المستودع بأكمله قبل تقديم مساهمة مركزة.

| مجال التغيير                       | ابدأ من هنا                                                                                                                                                   | حد مهم / فخ شائع                                                                                                         |
| ---------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------ |
| استيعاب المصادر واستخراجها         | [خريطة backend](api/app/README.md)، [أمان الاستيعاب](docs/INGESTION_VALIDATION.md)                                                                            | عامل كل مصدر كبيانات خاملة غير موثوقة؛ حافظ على المحددات الخاصة بكل وسيط وprovenance أداة الاستخراج.                     |
| Corpus Builder والمراجعة           | [خريطة تطبيق backend](api/app/README.md)، [ميزة frontend](web/src/features/corpus-builder/README.md)، [المكونات](web/src/components/corpus-builder/README.md) | `corpus/corpus_builder.py` و`PdfCorpusBuilder.vue` مالكَا orchestration/توافق، وليسا موقعاً افتراضياً لمنطق domain جديد. |
| metadata والادعاءات والأدلة        | [metadata schemas](docs/METADATA_SCHEMAS.md)، [Metadata Memory](docs/METADATA_MEMORY.md)، [سياق المشروع](docs/PROJECT_CONTEXT.md)                             | أبقِ الاشتقاق والتقييم والسلطة وحالة القيمة والمراجعة والدليل مميزة؛ لا تسطحها في قيمة أو علم واحد.                      |
| Research والاسترجاع والـ pipelines | [backend الخاص بـ Pipeline](api/app/pipelines/README.md)، [واجهة Pipeline](web/src/components/pipelines/README.md)، [البنية](docs/ARCHITECTURE.md)            | درجات retrieval والفهارس حالة مشتقة. الربط الدقيق بين evidence/support حالة بحثية حتمية.                                 |
| REST أو GraphQL أو realtime        | [خريطة backend](api/README.md)، [عملاء API في frontend](web/src/api/README.md)، [GraphQL](docs/GRAPHQL.md)، [realtime](docs/REALTIME.md)                      | REST تملك mutations؛ GraphQL للقراءة فقط؛ رسائل WebSocket تشير إلى التغيير ويجب أن يتبعها قراءة قياسية.                  |
| واجهة frontend أو الحالة           | [مساحة عمل frontend](web/README.md)، [خريطة التطبيق](web/src/README.md)، [طبقة domain](web/src/domain/README.md)                                              | أبقِ النصوص الموجهة للمستخدم في i18n، وحافظ على سلوك WCAG، وتجنب اعتماديات جديدة على legacy runtime المتبقي.             |
| مواقع البحث الثابتة / SDK          | [مساحة عمل frontend](web/README.md)، `web/site/`، `web/sdk/`، `api/app/site_publication.py`                                                                   | الملفات المولدة `api/app/site_assets/derridai-*.js` مخرجات بناء؛ عدّل مصادر TypeScript/Vue الخاصة بها وأعد التوليد.      |
| الاختبارات وCI                     | [اختبارات backend](tests/README.md)، [اختبارات frontend](web/tests/README.md)، [المساهمة](CONTRIBUTING.md)                                                    | اختبارات contract منفصلة عمداً عن تشغيل backend الواسع؛ لقطات characterization تتغير فقط لتغييرات سلوك مفهومة.           |
| cELF/المواصفة أو المتطلبات         | [SPECIFICATION.md](SPECIFICATION.md)، [المتطلبات](docs/requirements/README.md)                                                                                | حافظ على معرفات المتطلبات المعيارية والتتبّع؛ يجب ألا تعيد تفاصيل التنفيذ تعريف دلالات cELF بصمت.                        |

## خريطة المستودع

- `api/app/` — FastAPI backend: المصادر/corpus، وخدمات قراءة cELF، وGraphQL، وrealtime، وprovenance، وpipelines، وRAG، والمزوّدون، والاستمرارية، وjobs.
- `web/src/` — تطبيق Vue 3: views وcomponents وPinia stores وrouting وAPI clients وrealtime client ووحدات المجال وطبقة التوافق legacy المعزولة المتقلصة.
- `web/sdk/` — SDK من TypeScript محايد تجاه الأطر لتحميل المنشورات، والاسترجاع المحلي، والاستشهادات، والتعليقات، وprovider injection، وResearch.
- `web/site/` — نقطة دخول Vue للموقع المولد وcompatibility adapter لـ runtime مواقع البحث القابلة للنقل.
- `booknlp-worker/` — BookNLP worker اختياري ومعزول لـ Document Intelligence.
- `tests/` — اختبارات backend وregression وcontract وrelease-consistency وarchitecture.
- `web/tests/frontend/` — اختبارات Vitest للمكونات/domain.
- `web/tests/e2e/` — تغطية Playwright للتطبيق وStorybook وaccessibility وcharacterization.
- `docs/` — عقود architecture/domain الحالية وملاحظات الإصدارات التاريخية.
- `data/` — حالة التشغيل المحلية؛ يتجاهلها Git باستثناء placeholders. لا ترفع محتوياتها.

## الوثائق

ابدأ بالوثائق التي تصف السلوك الحالي:

- [User Guide](docs/USER_GUIDE.md) — مرجع الميزات وسير العمل
- [Architecture](docs/ARCHITECTURE.md) — حدود التشغيل والسلطة والاستمرارية وتدفق البيانات
- [cELF 1.0 specification](SPECIFICATION.md) — نموذج المعلومات المعياري ومتطلبات المطابقة
- [Project context](docs/PROJECT_CONTEXT.md) — الأساس البحثي والقدرات المنفذة/المقصودة
- [GraphQL](docs/GRAPHQL.md) — واجهة قراءة cELF فقط
- [Realtime](docs/REALTIME.md) — بروتوكول WebSocket وإعادة المزامنة
- [Document Intelligence](docs/DOCUMENT_INTELLIGENCE.md) — التحليل اللغوي المشتق وحزم اللغات
- [Source ingestion](docs/INGESTION_VALIDATION.md) — الأمان وحدود الموارد ودقة الاستخراج
- [Metadata schemas](docs/METADATA_SCHEMAS.md) — عقود حقول قابلة للتهيئة وتعليمات النماذج
- [Metadata memory](docs/METADATA_MEMORY.md) — السوابق المراجعة وحدود السلطة
- [FieldAssertion migration](docs/FIELD_ASSERTION_MIGRATION.md) — نموذج assertions القياسي وعمل التوافق
- [Code readability](docs/CODE_READABILITY.md) — اصطلاحات التسمية والتوثيق والمنطق المعقد وإعادة الهيكلة
- [CONTRIBUTING.md](CONTRIBUTING.md) و[AGENTS.md](AGENTS.md) — قواعد التطوير وبوابات الجودة

يوجد سجل الإصدارات في [CHANGELOG.md](CHANGELOG.md) و`docs/notes/<version>.md`. ملاحظات الإصدارات المحددة بإصدار سجلات تاريخية وليست وثائق بنية حالية أو backlog.

## الترخيص

DerridAI مرخّص بموجب [GNU Affero General Public License v3.0](LICENSE).

Copyright © 2026 Aaron John Schlosser, PhD. ويعرض التطبيق أيضاً © 2026 The New England Transcendental Club of California.
