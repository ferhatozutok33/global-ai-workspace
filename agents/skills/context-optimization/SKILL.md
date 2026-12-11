---
name: context-optimization
description: "Büyük dosyalar, uzun log/test/git diff çıktıları veya PDF/belge özetlemede rtk, fastsh, doc_intel ve context_pack ile bağlamı sıkıştırmak ve token tüketimini azaltmak için kullan."
---

# Bağlamı görevle sınırla

1. Karar vermek için gereken soruları yaz. Mevcut indeks, durum notu, karar kimliği veya dosya başlıklarıyla başlayıp ilgili bölüm ve satırlara in.
2. Uzun içerikte `fastsh`, `rtk` (uzun `git diff`/`git status`/test çıktılarında; ham çıktı için `rtk recall` veya `rtk proxy`, Python testlerinde venv `PATH`'i gerekir) ve hedefli arama/özet kullan; tüm geçmişi, Tool Registry’yi ve bütün Skills’i varsayılan olarak okuma. Uygunsa ve paylaşım yetkisi varsa Hydrogen’dan kaynak referanslı çıkarım iste.
3. Çıkarımda bulgu, kaynak, varsayım ve belirsizliği ayrı tut. Kritik iddiaların dayanağını doğrudan kontrol et. Özetin kaynak kapsamını aşıp aşmadığına bak.
4. Handoff sırf uzunluk nedeniyle zorunlu değildir; kaliteyi kesmeden cache ve bağlamı koru. Devir gerekiyorsa kısa bir devam kaydı hazırla ve yeni oturum öner; amaç, doğrulanan durum, aktif dosyalar, açık karar ve ilk sonraki adımı ilgili projenin mevcut hafızasına bağla.

Çıktı, kaynakları gösteren kısa bir çalışma bağlamı veya devir özetidir.
