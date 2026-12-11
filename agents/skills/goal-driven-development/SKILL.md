---
name: goal-driven-development
description: "Yalnız ölçülebilir bir hedefe ulaşana kadar çok adımlı iteratif geliştirme, gerçek araç değerlendirmesi ve checkpoint/rollback gerektiğinde kullan ('Goal mode aç', 'Deep Goal Mode kullan', 'referans videoya yaklaş', 'Goal durumunu/durmasını/devamını yönet'). Basit/tek adımlı işlerde tetikleme."
---

# Goal-Driven Development Loop

- **Ne zaman KULLANMA:** Basit veya tek adımlı işlerde Goal Mode, sözleşme veya iterasyon başlatma; doğrudan normal yürütmeyi kullan. Yalnız yetkilendirilmiş görevlerde etkinleştir; interaktif Goal Mode ile salt okunur otonom scheduler'ı karıştırma.
- **Mevcut skill'lerle işbölümü:** Doğrulama/kök-neden/taze kanıt için `testing-and-validation`, bağımsız son denetim için `independent-review`, delta/RTK/token sıkıştırma için `context-optimization`, **DETERMINISTIC/SINGLE/CASCADE/CRITIQUE**, root model stickiness, kanıt-tabanlı escalation (`evaluate_escalation_evidence`) ve **Strict Codex Quota Preservation** için `agent-orchestration` geçerlidir (burada tekrarlanmaz).

## 1. Adaptive Modlar ve Goal Contract (18 alan)
- **FAST (1–3 iter / 300s):** Dar düzeltme, minimum plan, subagent yok.
- **STANDARD (5–8 iter / 900s):** Tam sözleşme, baseline, gerektiğinde Qwen failure-log triage.
- **DEEP (genişletilmiş bütçe / 2400s):** Çok kriterli değerlendirme, izole Git worktree (`create_isolated_worktree`), bağımsız review, stagnation durdurması; bütçe bitince en iyi doğrulanmış sonucu raporla.
- **Goal Contract:** `Objective`, `Scope`, `Reference inputs`, `Functional requirements`, `Acceptance criteria`, `Hard constraints`, `Quality metrics`, `Baseline`, `Evaluation method`, `Allowed tools`, `Allowed files`, `Protected paths`, `Time/Iteration/Call budgets`, `Resource limits`, `Stop conditions`, `Rollback strategy`, `Final deliverables`. Belirsiz toleransı uydurma.

## 2. Döngü, Güvenlik ve Kaynak Kuralları
1. **Plan → Baseline → Evaluate → Diagnose → Improve → Checkpoint/Rollback → Verify:** [goal_loop.py](../../v4/core/goal_loop.py) her iterasyonda `contract`, `baseline`, `reference_inputs` ve `protected_paths` (evaluator/test fixture) SHA-256 mührünü kontrol eder. (Not: SHA-256 mührü süreç içi bütünlük kontrolüdür, işletim sistemi izin sınırı değildir; gerçek izolasyon `allowed_files` kapsam denetimi, salt okunur Qwen sandbox'ı ve izole Git worktree ile sağlanır.)
2. **Güvenli Checkpoint / Rollback:** Başlangıçta ve her geri almada yalnız `allowed_files` geri yüklenir; kullanıcının sonradan değiştirdiği veya izlenmeyen/ignored dosyalar asla silinmez (dış değişiklikte `GoalSafetyError` ile durur).
3. **Stagnation (≥3 ilerlemesiz iterasyon):** Aynı hata/diff sürerse veya süre/çağrı/iterasyon bütçesi dolarsa dur (resume sırasında harcanmış süre/bütçe sıfırlanmaz; Gemini Supervisor modunda Codex'e geçilmez).
4. **Visual Reference & Kaynak:** Referans kareleri bir kez cache'le; SSIM/PSNR tek başına yeterli değildir; render öncesi `v4ctl stop` ile (yalnız başka görev kilidi yoksa) Qwen VRAM'ini boşalt. FFmpeg/OpenCV gerekmedikçe önceden kurma.
5. **Doğal dil:** `"Goal mode aç"`, `"Deep Goal Mode kullan"`, `"Goal durumunu göster"` (`v4ctl goal-status`), `"Goal çalışmasını durdur"` (`v4ctl goal-stop`), `"Son checkpoint'ten devam et"` (`v4ctl goal-resume`).
