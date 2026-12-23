---
name: local-inference-optimization
description: "Yeni lokal model, Ollama/backend veya donanım değişikliğinde ya da performans düşüşünde kontrollü benchmark yapmak için kullan."
---

# Lokal Inference Optimizasyonu (V4)

1. **Tetiklenme:** Yalnız kullanıcı isteği veya model/Ollama/donanım/ayar değişikliği sonrası; gözetimsiz ağır benchmark açma. Politika ve tek GPU işi sınırı `AGENTS.md` üzerinden korunur.
2. **Ön hazırlık:** Gözlem penceresini, scheduler ve mevcut yükü salt okunur kontrol et. Gerekirse `v4ctl auto-off` al, bitişte önceki durumu geri yükle; AC güçte ve tek GPU işiyle çalış.
3. **Baseline ve ölçüm:** Önce mevcut kaydı kullan; gerekirse `python ~/.agents/v4/bench/run_benchmark.py --mode full --label <ad> --out ~/.agents/v4/bench/results/<ad>.json` koş. Soğuk yükleme, sıcak medyan (≥6 tekrar, benzersiz önek), prefill/decode tok/s, VRAM/RAM/sıcaklık ve doğruluk (precision, recall, long-context) ayrı kaydedilir.
4. **Tek değişkenli deney:** Her deneyde tek parametre değiştir (kontrol-aday-kontrol); sonuçları `~/.agents/v4/bench/PLAN.md` ve `results/` içine kaydet.
5. **Kabul / geri alma:** Yalnız tekrarlanabilir fayda sağlayan ve JSON schema / tool calling / güvenlik / V4 regresyonunu (`tests/test_v4_acceptance.py`) bozmayan değişiklikleri kabul et; diğerlerini geri al.
