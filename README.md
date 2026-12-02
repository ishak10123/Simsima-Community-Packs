# Simsima Community Packs

المستودع الرسمي العام لفهرس وحزم تعريب مجتمع **Simsima LiveTranslate**.

## البنية

- `packs/<pack_id>/metadata.json` و`packs/<pack_id>/v<N>.json`: ملفات التعريبات المعتمدة بصيغة `simsima.translation_pack` (الإصدار `1`).
- `index/games/<game_key>.json`: فهارس سريعة لكل لعبة تُولَّد آليًا عبر GitHub Actions ويقرؤها برنامج Simsima مباشرة دون الحاجة لتسجيل الدخول.
- `index/authors/gh_<id>.json`: فهرس حزم كل مساهم حسب معرّف GitHub.
- `index/catalog.json`: الفهرس العام للألعاب المتاحة.
- `config/authors.json`: صلاحيات المساهمين (`moderator`, `trusted`, `banned`) وسياسة اعتماد المساهمين الجدد.
- `.github/workflows/`: التحقق التلقائي من صحة الحزم، ومنع النصوص المشكّلة بصريًا، وإعادة بناء الفهارس، ومراجعة طلبات النشر (Pull Requests).

## تشغيل الاختبارات والتحقق محليًا

```bash
python -m unittest discover -s tests -t tests -v
python scripts/build_index.py --verify
```
