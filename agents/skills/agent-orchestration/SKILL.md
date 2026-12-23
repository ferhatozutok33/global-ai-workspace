---
name: agent-orchestration
description: "T3 Code paralel/kapsamlı iş bölümü, DETERMINISTIC/SINGLE/CASCADE/CRITIQUE yönlendirme, Helium/Neon/Qwen seçimi, worktree ve kota/devir akışında kullan. Basit işlerde tetikleme."
---

# T3 Orkestrasyon ve Adaptif Yönlendirme (V4.6)

- **Yürütme Desenleri (`v4ctl route` / [routing_policy.json](../../v4/config/routing_policy.json)):**
  - **DETERMINISTIC:** Python/Git/`fastsh`/`rtk`/`ripwire`/`ruff`/`ast-grep`/`gitleaks`/`osv-scanner`/MATLAB yeterliyse LLM çağırma.
  - **SINGLE (Varsayılan):** Basit/düşük riskli işi tek modelle, ek worker/review olmadan minimum reasoning ile çöz.
  - **CASCADE:** Uygun salt-okunur/orta işte ekonomik modelden başla (Qwen yazma işine verilmez); yalnız **somut kanıt sinyaliyle** (failing test, invalid JSON, overflow, stagnation) yükselt (varsayılan maks. `1` yükseltme).
  - **CRITIQUE:** Anlamlı kod paketinde standart bağımsız denetim uygula; yüksek riskte uzman incelemesi ekle.
- **Roller ve Politika:** Supervisor'ı kullanıcı seçer. **GPT/Codex Opt-In** ve ücretli fallback yasağı tek kaynak `~/.codex/AGENTS.md`'dedir. Varsayılan bulut hattı Antigravity (`Helium Medium` rutin / `High` karmaşık; `Neon High` derin analiz/uzman; Native Orchestrator aktifken rutin işte harici Helium açma) + ücretsiz OpenCode (`opencode/deepseek-v4.1-flash-free`) + lokal Qwen. Model reasoning sınırları, Native Orchestrator ve `ReviewCache` CLI detayları için gerektiğinde [orchestration-details.md](references/orchestration-details.md) aç.
- **Standart Bağımsız Denetim:** Tamamlanan anlamlı kod paketini `delegate_task` ile `opencode/deepseek-v4.1-flash-free` (`options: { variant: "high" }`, `role: "review"`, `interactionMode: "plan"`) üzerinden salt okunur denetlet. Yalnız paylaşılabilir asgari diff ve test kanıtı ver; değişmemiş revizyonda `v4ctl review-cache` kontrol et. Kota doluysa tekrar döngüsü veya ücretli/GPT fallback açma (`BLOCKED` raporla).
- **Delegasyon Sözleşmesi & Revizyon Devri:** Gönderimde `hedef`, `baz commit`, `kapsam sınırı`, `bitiş ölçütü` ve `beklenen kanıt` belirt; dönüşte `PASS/FAIL/BLOCKED/UNVERIFIED`, `kanıt ref`, `yapılan kontrol` ve `açık kalan` iste — Supervisor kanıtı doğrulamadan `PASS` kabul etmez; kota/timeout/izin arızalarını görev hatasından ayır. Uzun oturum devrinde yalnız `son doğrulanmış commit SHA`, `tamamlanan kontrol`, `açık engel` ve `tek sonraki adım` taşı; yeni oturum ilk iş revizyonu doğrulasın.
- **Worktree & Sağlık:** Bağımsız büyük yazma işinde T3 worktree kullan (dosya başına tek yazar). Delegeleri `t3_thread_send` ile yeniden kullanma. Üst üste hata/rate-limit veren sağlayıcıya cooldown uygula. Haftalık rapor için `v4ctl weekly-report`, ölçülebilir iteratif hedefte [goal-driven-development](../goal-driven-development/SKILL.md) kullan.
