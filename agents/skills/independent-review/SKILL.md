---
name: independent-review
description: "Kritik mühendislik, araştırma, doküman veya birden çok disiplin içeren teslimatın bağımsız ve kanıta dayalı son incelemesini yap."
---

# Bağımsız teslim incelemesi

1. Teslimatı, kabul ölçütünü ve hata etkisini belirle. Anlamlı kod paketleri için [agent-orchestration](../agent-orchestration/SKILL.md) içindeki standart DeepSeek denetimini uygula.
2. Risk gerektiriyorsa uygun uzmanla özgün kaynak üzerinden dar bir kontrol yap. Kodda uzman incelemesi standart denetime eklenir. Mevcut Codex/Astra izinlerini koru. Problemi, doğrulanmış girdileri, birimleri, revizyonu ve kabul ölçütünü ver. İlk turda çözümü, beklenen sonucu ve diğer denetçilerin bulgularını mümkünse paylaşma.
3. İddiaları ham kanıt, varsayım ve geçerli sürüme karşı kontrol et. Riskli değişiklikte etkilenen bağımlılıkları ve güvenlik varsayımlarını hedefli incele (gerektiğinde on-demand `v4ctl sec-gitleaks` ve offline `v4ctl sec-osv` ile, secret değerini bağlama taşımadan ve otomatik paket/geçmiş değişikliği yapmadan). Kritik hesapta birim ve sınır değerini, araştırmada birincil kaynağı, belgede sayı ve biçimi doğrula. Doğrulanmış bulguyu henüz sınanmamış önemli riskten ve eksik kontrolden ayrı tut. Çelişkide varsayımları, kaynak revizyonlarını ve sayısal sonuçları izleyip belirleyici hesabı yeniden üret. Çoğunluk oylamasını karar ölçütü olarak kullanma.
4. Somut bulguları etki sırasıyla, konum ve kanıtla raporla. Düzeltmeleri birleştirmeden önce ilgili doğrulamayı yeniden çalıştır. Denetim engellendiyse kalan kısıtı açıkla. Geri bildirim alındığında ezbere onaylama yapma; önce kod tabanındaki gerçeklikle doğrula, hatalıysa teknik kanıtla itiraz et.

Çıktı, öncelikli bulgular, doğrulama kapsamı ve kalan kanıt açıklarıdır.
