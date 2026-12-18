---
name: context-optimization
description: "Büyük dosyalar, uzun log/test/git diff çıktıları veya PDF/belge özetlemede rtk, fastsh, doc_intel ve context_pack ile bağlamı sıkıştırmak ve token tüketimini azaltmak için kullan."
---

# Bağlamı görevle sınırla

1. Karar vermek için gereken soruları yaz. Mevcut indeks, durum notu, karar kimliği veya dosya başlıklarıyla başlayıp ilgili bölüm ve satırlara in.
2. Uzun içerikte `fastsh smart_digest` veya `rtk` kullan. Güncellik önemliyse destekleyen araçta `--fresh` kullan ve özgün kaynağı doğrula. Ham çıktı gerektiğinde `rtk recall` veya `rtk proxy` kullan. Python testleri için venv `PATH`’ini gözet. Worker ihtiyacı için [agent-orchestration](../agent-orchestration/SKILL.md) ölçütlerini uygula.
3. Çıkarımda bulgu, kaynak, varsayım ve belirsizliği ayrı tut. Kritik iddiaların dayanağını doğrudan kontrol et. Özetin kaynak kapsamını aşıp aşmadığına bak.
4. Sırf bağlam uzadı diye oturumu değiştirme. Sonuçları ilgili girdi ve revizyon geçerliyken yeniden kullan. Devir gerekiyorsa [project-memory](../project-memory/SKILL.md) ile kısa durum kaydı hazırla.

Çıktı, kaynakları gösteren kısa bir çalışma bağlamı veya devir özetidir.
