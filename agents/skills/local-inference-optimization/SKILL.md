---
name: local-inference-optimization
description: "Yeni lokal model kurulduğunda, Ollama/backend veya donanım değiştiğinde, performans düşüşü görüldüğünde ya da model/context ayarı değiştirildiğinde kontrollü benchmark ve optimizasyon yapmak için kullan."
---

# Lokal Inference Optimizasyonu (V4)

1. **Ne zaman tetiklenir:** Yalnız kullanıcı isteğiyle veya model/Ollama/donanım/ayar değişikliği sonrası; güncellemelerde gözetimsiz ağır benchmark başlatma. Supervisor'dan bağımsız çalışır ve Strict Codex Quota Preservation kuralını korur.
2. **Ön hazırlık:** `v4ctl auto-off` ile otonom zamanlayıcıyı geçici duraklat (bitişte eski durumuna geri al). AC güçte, boşta ve tek GPU işi (`max_concurrent=1`) ile çalış.
3. **Baseline ve tavan hesabı:** Önce `python ~/.agents/v4/bench/run_benchmark.py --mode full --label <ad> --out ~/.agents/v4/bench/results/<ad>.json` çalıştır. Soğuk yükleme, sıcak medyan (≥6 tekrar, benzersiz prompt öneki), prefill/decode tok/s, VRAM/RAM/sıcaklık/güç ve uçtan uca görev doğruluğunu (precision, recall, no-findings, long-context, METURad pilot) ayrı kaydet.
4. **Tek değişkenli deney döngüsü:** Her deneyde tek bir parametre değiştir, kontrol-aday-kontrol sırasıyla ölç, sonuçları (başarısız olanlar dahil) `~/.agents/v4/bench/PLAN.md` ve `results/` içine kaydet.
5. **Kabul ve geri alma:** Yalnız tekrarlanabilir fayda sağlayan, tool calling / JSON schema / long-context / güvenlik / V3-V4 regresyonunu bozmayan değişiklikleri kabul et; diğerlerini geri al. Finalde `pytest ~/.agents/v4/tests/test_v4_acceptance.py` koş ve `~/.agents/v4/` git deposuna commit et.
