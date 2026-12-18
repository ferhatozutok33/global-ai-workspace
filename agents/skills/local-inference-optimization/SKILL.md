---
name: local-inference-optimization
description: "Yeni lokal model kurulduğunda, Ollama/backend veya donanım değiştiğinde, performans düşüşü görüldüğünde ya da model/context ayarı değiştirildiğinde kontrollü benchmark ve optimizasyon yapmak için kullan."
---

# Lokal Inference Optimizasyonu (V4)

1. **Ne zaman tetiklenir:** Yalnız kullanıcı isteğiyle veya model/Ollama/donanım/ayar değişikliği sonrası; güncellemelerde gözetimsiz ağır benchmark başlatma. Supervisor'dan bağımsız çalışır ve Strict Codex Quota Preservation kuralını korur.
2. **Ön hazırlık:** Gözlem penceresini, scheduler ve mevcut yükü önce salt okunur kontrol et. Otonom zamanlayıcıya yalnız yetkili deney gerektiriyorsa ve gözlemi aksatmayacaksa `v4ctl auto-off` uygula, bitişte önceki durumu geri yükle. AC güçte ve tek GPU işi (`max_concurrent=1`) ile çalış.
3. **Baseline ve tavan hesabı:** Karşılaştırılabilir mevcut kaydı kullan. Yeni koşu gerekiyorsa önce hedefli ölç. Tam koşu gerekliyse `python ~/.agents/v4/bench/run_benchmark.py --mode full --label <ad> --out ~/.agents/v4/bench/results/<ad>.json` kullan. Soğuk yükleme, sıcak medyan (benchmark için ≥6 tekrar, benzersiz prompt öneki), prefill/decode tok/s, VRAM/RAM/sıcaklık/güç ve uçtan uca doğruluğu (precision, recall, no-findings, long-context, gerçek proje pilotu) ayrı kaydet.
4. **Tek değişkenli deney döngüsü:** Her deneyde tek bir parametre değiştir, kontrol-aday-kontrol sırasıyla ölç, sonuçları (başarısız olanlar dahil) `~/.agents/v4/bench/PLAN.md` ve `results/` içine kaydet.
5. **Kabul ve geri alma:** Yalnız tekrarlanabilir fayda sağlayan, tool calling / JSON schema / long-context / güvenlik / V3-V4 regresyonunu bozmayan değişiklikleri kabul et. Diğerlerini geri al. V4 kodu değiştiğinde ilgili kabul testlerini çalıştır (`~/.agents/v4/tests/test_v4_acceptance.py`). Deney ve üretim kayıtlarını ayrı tut.
