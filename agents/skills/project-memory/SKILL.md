---
name: project-memory
description: "Proje hafızasını (STATUS.md, DECISIONS.md, PROJE_GUNLUGU, INDEX.md) güncellemek, teknik karar/kanıt kaydetmek veya oturum devri (handoff) hazırlamak için kullan."
---

# Projeye özgü kayıtları sürdür

1. Proje kökündeki çalışma kurallarından durum, aktif dosya indeksi ve karar kaydının yerini bul. Mevcut eşdeğerleri kullan. Kayıtlar yetersizse ihtiyaca göre AGENTS.md, README.md, PROJECT_CONTEXT.md, REQUIREMENTS.md, DECISIONS.md, PROGRESS.md, TASKS.md veya CHANGELOG.md öner.
2. Anlamlı değişiklikte tamamlanan işi, dayanak yolunu, açık soruyu ve sıradaki doğrulanabilir adımı güncelle. Tekrarlayan somut hatada orantılı bir test veya yapısal kontrol eklemeyi değerlendir. Karar kaydına gerekçeyi, varsayımları, doğrulama türünü ve önceki karara referansı ekle. CAD, simülasyon ve fiziksel kanıtı ayrı belirt. Her doğrulama kaydında sürümü, açık sonucu (geçti, başarısız, engellendi veya bekliyor) ve kanıtı birlikte aktar. Geçmiş sonucu kendi sürümüne bağla. Yeni revizyona ancak kanıtın o revizyon için de geçerli olduğu açıkça doğrulanmışsa taşı.
3. Uzun vadeli teknik projede mevcut gereksinim ve risk kayıtlarını kullan. Eksik izlenebilirliği gerekli olduğunda [mühendislik doğrulama referansındaki](../testing-and-validation/references/engineering-verification.md) alanlarla mevcut kayda ekle.
4. Aktif bağlantıları yerel olarak doğrula. Değişen sürümü güncel göster ve eski kayda izlenebilir bir referans bırak. Çalışılan proje dışındaki kayıtları kapsamın dışında tut.
5. Devirde kaydın yeni sohbet için yeterli olduğunu kontrol et. Yeni oturum güncel dosyayı, son kararı ve ilk işi kayıtlardan bulabilmeli; gerektiğinde [oturum devri şablonunu](../../memory/HANDOFF_TEMPLATE.md) kullan.
6. Proje dışı veya projeler arası kalıcı tercih, karar ve hızlı yakalama ("hatırla", "kaydet", "yakala", "durumu kaydet") için [merkezi hafıza indeksini](../../memory/INDEX.md) kullan; bütün dosyaları değil yalnız ilgili bölümü oku ve bir notu bağımsız doğrulama yerine sayma.
7. Görsel dersleri mevcut proje Markdown’ında veya uygun Obsidian `06_Lessons/` kaydında [Visual_Lesson_Note](../../memory/Templates/Visual_Lesson_Note.md) ile tut. Tek kayıt kullan ve gerektiğinde bağlantı ver. Görseli çoğaltmadan kaynak yolunu ve kullanım hakkını kaydet. Kullanıcı tercihi, ajan değerlendirmesi ve ölçülmüş performansı ayır. Karar gerekçesini, revizyonu ve metrikleri sürüme bağla. Proje veya tekil tercihi otomatik global kurala dönüştürme. Geri çağırma için [Creative Studio](../creative-video-production/SKILL.md) iş akışını kullan.

Çıktı, güncellenen kayıtlar ve doğrulanan bağlantılar ya da gerekiyorsa en küçük kayıt önerisidir.
