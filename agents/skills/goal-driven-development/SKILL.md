---
name: goal-driven-development
description: "Yalnız ölçülebilir hedefe kadar çok adımlı iteratif geliştirme ve checkpoint/rollback gerektiğinde kullan ('Goal mode aç', 'Deep Goal Mode'). Basit işlerde tetikleme."
---

# Goal-Driven Development Loop

- **Kapsam:** Basit/tek adımlı işlerde Goal Mode açma. Yalnız yetkilendirilmiş görevlerde kullan; interaktif Goal Mode ile salt okunur otonom scheduler'ı karıştırma. Doğrulama (`testing-and-validation`), inceleme (`independent-review`), sıkıştırma (`context-optimization`) ve yönlendirme/kota (`agent-orchestration`) kuralları kendi skill'lerinden geçerlidir.

## 1. Modlar ve Goal Contract (18 alan)
- **FAST (1–3 iter / 300s):** Dar düzeltme, minimum plan, subagent yok.
- **STANDARD (5–8 iter / 900s):** Tam sözleşme, baseline, gerekirse Qwen log triage.
- **DEEP (2400s):** Çok kriterli değerlendirme, izole Git worktree (`create_isolated_worktree`), bağımsız review, stagnation durdurması; bütçe bitince en iyi doğrulanmış sonucu raporla.
- **Sözleşme alanları:** `Objective`, `Scope`, `Reference inputs`, `Functional requirements`, `Acceptance criteria`, `Hard constraints`, `Quality metrics`, `Baseline`, `Evaluation method`, `Allowed tools`, `Allowed files`, `Protected paths`, `Time/Iteration/Call budgets`, `Resource limits`, `Stop conditions`, `Rollback strategy`, `Final deliverables`. Belirsiz tolerans uydurma.

## 2. Döngü, Güvenlik ve Komutlar
1. **Plan → Baseline → Evaluate → Diagnose → Improve → Checkpoint/Rollback → Verify:** [goal_loop.py](../../v4/core/goal_loop.py) her iterasyonda `contract`, `baseline`, `reference_inputs` ve `protected_paths` SHA-256 mührünü (süreç-içi bütünlük; gerçek izolasyon `allowed_files` + izole worktree) doğrular.
2. **Güvenli Rollback:** Yalnız `allowed_files` geri yüklenir; kullanıcı değişiklikleri veya izlenmeyen dosyalar silinmez (`GoalSafetyError`).
3. **Stagnation (≥3 ilerlemesiz iterasyon):** Aynı hata/diff sürerse veya bütçe dolarsa dur (resume bütçeyi sıfırlamaz). Render öncesi kilit yoksa `v4ctl stop` ile Qwen VRAM'ini boşalt.
4. **Komutlar:** `"Goal mode aç"`, `"Deep Goal Mode kullan"`, `v4ctl goal-status`, `v4ctl goal-stop`, `v4ctl goal-resume`.
