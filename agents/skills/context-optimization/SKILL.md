---
name: context-optimization
description: "Büyük repo, uzun log/diff, PDF özeti ve token tasarrufu. ripwire, rtk, fastsh, doc_intel, context_pack."
---

# Bağlamı görevle sınırla

1. Önce hedefi ve kabul kanıtını belirle. İndeks, başlık veya sembolden ilgili satırlara in. Özetlemede dosya:satır, sürüm, birim, hata ve karşı kanıtı koru. Kesik veya çelişkili sonuçta özgün kaynağı genişlet.
2. **Araç seçimi:** Çok-dilli kodda `ripwire <dir> --for="GÖREV" --format=lines` veya `--callers=SYM`; V4 değişikliğinde önce `v4ctl test-select` ile kapsamı gör, gerekirse `--run`; uzun terminal/git/pytest çıktısında `rtk` veya `fastsh`; uzun not/hafızada `v4ctl mem-search`; büyük belgede `doc_intel` / `context_pack`. Ham çıktı gerektiğinde `rtk recall` / `rtk proxy` kullan.
3. Prefix-cache dostu sıra izle: sabit kural/görevi başa, değişken diff/çıktıyı sona koy. Bulgu, kaynak ve belirsizliği ayır.
4. Aynı araç çıktısını tekrar taşıma. V4 paketinde `packet_chars` çerçeveli karakter, `total_chars` dosya metnidir, token değildir. `truncated` varsa eksik satırları hedefle. Sırf bağlam uzadı diye oturum açma; revizyon geçerliyken sonucu yeniden kullan. Devir gerekirse [project-memory](../project-memory/SKILL.md) ile revizyona bağlı kısa kayıt bırak.
