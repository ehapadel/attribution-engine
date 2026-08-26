# Strict Hierarchical Attribution Engine

**Reverse attribution for teams whose click-to-deal tracking is broken.**

Most attribution walks forward: click → visit → form → deal. That path needs a
working integration between ad platforms and internal systems. When the
integration does not exist, and building one costs more than the decision is
worth, the forward path produces nothing you can spend money on.

This engine walks backwards. It starts from the deals that **actually closed**,
as proven by the reporting layer that reads the production database, and looks
for each of those customers inside every acquisition source. The link is
**identity**, not tagging, so no integration is required.

Every match declares its own confidence, and the engine stops at the first layer
that succeeds, so certainty is never blended with likelihood in the output file.

---

## The confidence ladder

Layers are tested in order, per source. First hit wins.

| Order | Layer | Confidence | Rule |
|:--:|---|:--:|---|
| 1 | `phone` | **100** | exact match on the last 9 digits |
| 2 | `email` | **100** | exact match, normalised |
| 3 | `company_domain` | **95** | corporate domain only, public mailboxes excluded |
| 4 | `company_name` | **85** | ≥ 3 shared meaningful tokens after stop-word removal |

Layers are never summed. A customer matched by phone needs no second proof, and
a customer matched by name alone does not become certain by repetition.

---

## What it outputs

One row per closed deal, with four added columns:

| Column | Meaning |
|---|---|
| `sources_detailed` | `Meta:phone,Mail:company_domain` — every source and how it matched |
| `sources` | `Meta,Mail` — the source list alone |
| `confidence` | the highest confidence achieved for that deal |
| `touch_type` | `single_touch` · `multi_touch` · `unattributed` |

That is the file that answers the only two questions a budget meeting needs:
where did the revenue come from, and how many touches did it take.

---

## Architecture

```
  sources                normalisation            matching                 output
  ─────────              ─────────────            ────────                 ──────
  ad platform A   ┐      phone → last 9 digits    per source, in order:    one row
  ad platform B   ├──►   email → lowercase   ──►  phone   (100)       ──►  per deal
  ad platform C   │      email → domain           email   (100)            + sources
  mailing DB      ┘      name  → token set        domain   (95)            + confidence
                                                  name     (85)            + touch type
  closed deals ───────────────────────────────►   (first hit wins)
  (source of truth)
```

Each source is indexed **once**: sets for phone, email and domain, and an
inverted index for name tokens. A name test then costs "tokens in the target"
instead of "rows in the source" — the change that took a run from hours to
minutes on a database of roughly half a million records.

---

## Usage

```bash
pip install -r requirements.txt
cp config/config.example.yaml config/config.yaml   # then edit the paths
python src/attribution_engine.py -c config/config.yaml
```

The repository ships with synthetic sample data, so the command above runs
end to end before you point it at anything real.

```
indexed Meta               60 rows
indexed TikTok             40 rows
indexed Snapchat           18 rows
indexed Mail              460 rows
targets (closed deals):   120 rows
written -> output/attribution.xlsx
```

Sources, columns, stop-words, public domains and thresholds all live in the YAML
file. Nothing about a specific market or language is hard-coded.

---

## Design decisions worth knowing

**The CRM is not the source of truth.** If records are entered in monthly
batches after the sale, the CRM documents what a salesperson remembered, not
what the market did. Use the reporting layer that reads the database.

**Last 9 digits of the phone.** Enough to survive country codes, spacing and
`(0)` prefixes, short enough not to invent matches. Tune with `phone_tail`.

**Public mailbox domains are excluded from the domain layer.** Leave them in and
every customer appears to come from every source at once.

**Three shared tokens, not one.** Company names are full of legal forms and
generic trade words. Strip those first, then demand three real words in common.
Every loosening of a match rule raises the number of results and lowers their
value.

**Attribution here measures contribution, not sole causation.** A source
appearing in a customer's path does not mean it closed the deal alone.

---

## Origin

Built for a live commercial problem: several paid channels, a mailing database of
roughly half a million business records, no reliable UTM chain, no integration
budget, and a leadership question that could not wait — *which channel deserves
next quarter's budget?*

The answer changed the ranking of the channels, and the budget with it.

Full write-up (Arabic): **[ehaplil.com — case studies](https://www.ehaplil.com/case-studies/)**

---

<div dir="rtl">

## بالعربية

**محرك إسناد عكسي للفرق التي لا يعمل لديها تتبّع كامل من النقرة إلى الصفقة**

الإسناد المعتاد يمشي للأمام: نقرة، ثم زيارة، ثم نموذج، ثم صفقة، وهو يحتاج تكاملًا
تقنيًا بين المنصات الإعلانية والأنظمة الداخلية. حين لا يكون هذا التكامل متاحًا،
ولا تتناسب تكلفته مع حجم القرار المطلوب، لا يعطيك المسار الأمامي شيئًا يصلح
للإنفاق عليه.

هذا المحرك يمشي في الاتجاه المعاكس: يبدأ من الصفقات التي أُغلقت فعلًا كما يثبتها
تقرير التشغيل المبني على قاعدة البيانات، ثم يبحث عن كل عميل منها داخل كل مصدر
اكتساب على حدة. الرابط هنا هو **الهوية** لا الوسم، ولذلك لا يحتاج تكاملًا.

**سُلّم الثقة:** تطابق الجوال (100) ثم البريد (100) ثم النطاق المؤسسي (95) ثم اسم
المنشأة بثلاث كلمات دالة مشتركة على الأقل (85)، والمحرك يتوقف عند أول طبقة تنجح
ولا يجمع الطبقات، حتى لا يختلط اليقين بالترجيح في الملف النهائي.

**المخرج:** صف واحد لكل صفقة مغلقة، يحمل مصادرها ونوع تطابقها وأعلى درجة ثقة
وتصنيفها بين لمسة واحدة أو لمسات متعددة.

كل الإعدادات في ملف YAML واحد: المصادر، أسماء الأعمدة، الكلمات العامة، النطاقات
المستبعدة، وحدود المطابقة.

</div>

---

MIT © Ehap Adel · [ehaplil.com](https://www.ehaplil.com)
