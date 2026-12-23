---
name: context-optimization
description: "Büyük repo/dosya, uzun log/test/diff veya PDF özetlemede ripwire, rtk, fastsh, doc_intel ve context_pack ile token tasarrufu için kullan."
---

# Bağlamı görevle sınırla

1. Karar için gereken soruları yaz; tüm dosya/repoyu okumadan indeks, başlık veya sembolle başla.
2. **Araç seçimi:** Çok-dilli kodda `ripwire <dir> --for="GÖREV" --format=lines` veya `--callers=SYM`; değişen dosyaya özel hızlı testte `v4ctl test-select --run`; uzun terminal/git/pytest çıktısında `rtk` veya `fastsh`; uzun not/hafızada `v4ctl mem-search`; büyük belgede `doc_intel` / `context_pack`. Ham çıktı gerektiğinde `rtk recall` / `rtk proxy` kullan.
3. Prefix-cache dostu sıra izle: sabit kural/görevi başa, değişken diff/çıktıyı sona koy. Bulgu, kaynak ve belirsizliği ayır.
4. Sırf bağlam uzadı diye oturum açma; revizyon geçerliyken sonucu yeniden kullan. Devir gerekirse [project-memory](../project-memory/SKILL.md) ile revizyona bağlı kısa kayıt bırak.
