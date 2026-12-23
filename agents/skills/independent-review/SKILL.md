---
name: independent-review
description: "Kritik mühendislik, araştırma, doküman veya birden çok disiplin içeren teslimatın bağımsız ve kanıta dayalı son incelemesini yap."
---

# Bağımsız teslim incelemesi

1. Teslimatı, kabul ölçütünü ve hata etkisini belirle. Anlamlı kod paketleri için [agent-orchestration](../agent-orchestration/SKILL.md) içindeki standart DeepSeek denetimini uygula.
2. Risk gerektiriyorsa uygun uzmanla özgün kaynak üzerinden dar bir kontrol yap. Kodda uzman incelemesi standart denetime eklenir. Mevcut Codex/Astra izinlerini koru. Problemi, doğrulanmış girdileri, birimleri, revizyonu ve kabul ölçütünü ver. İlk turda çözümü, beklenen sonucu ve diğer denetçilerin bulgularını mümkünse paylaşma.
3. İddiaları ham kanıt, varsayım ve geçerli sürüme karşı kontrol et. Taslak aynen kullanılıp başarısız olsa en büyük zararı verecek tek somut senaryoyu (*pre-mortem*) ve en ağır varsayımı çürütebilecek tek kanıtı ara; **taslak sağlamsa koru, sırf revizyon için sahte sorun uydurma.** Riskli değişiklikte etkilenen bağımlılıkları ve güvenlik varsayımlarını hedefli incele (gerektiğinde on-demand `v4ctl sec-gitleaks` ve offline `v4ctl sec-osv` ile, secret değerini bağlama taşımadan ve otomatik paket/geçmiş değişikliği yapmadan). Kritik hesapta birim ve sınır değerini, araştırmada birincil kaynakla birlikte tarih, popülasyon ve payda/birim uyumunu (örn. `8/10 kişi ≠ %80`), planlamada en kırılgan bağımlılık için aynı süre/bütçede fallback ve geçiş sinyalini (*switch signal*), belgede sayı ve biçimi doğrula. Doğrulanmış bulguyu henüz sınanmamış önemli riskten ve eksik kontrolden ayrı tut. Çelişkide varsayımları, kaynak revizyonlarını ve sayısal sonuçları izleyip belirleyici hesabı yeniden üret. Çoğunluk oylamasını karar ölçütü olarak kullanma.
4. Somut bulguları etki sırasıyla, konum ve kanıtla raporla. Düzeltmeleri birleştirmeden önce ilgili doğrulamayı (orijinal hata vakası dahil) yeniden çalıştır. Denetim engellendiyse kalan kısıtı açıkla. Geri bildirim alındığında ezbere onaylama yapma; önce kod tabanındaki gerçeklikle doğrula, hatalıysa teknik kanıtla itiraz et.

Çıktı, öncelikli bulgular, doğrulama kapsamı ve kalan kanıt açıklarıdır. Karmaşık veya düzeltmeli teslimde bitmiş çıktıyla başla, ardından en önemli düzeltme ile kalan belirsizliği en fazla iki kısa satırda özetle (kesin çıktı biçimi istenmişse yalnız o biçimi döndür).
