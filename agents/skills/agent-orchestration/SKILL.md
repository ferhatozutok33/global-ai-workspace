---
name: agent-orchestration
description: "T3 Code'da kapsamlı veya paralel işleri alt görevlere bölmek, DETERMINISTIC/SINGLE/CASCADE/CRITIQUE yönlendirmesi, Antigravity (Hydrogen/Neon/Carbon) ile lokal Qwen arasında model/reasoning seçimi, worktree ve kota/devir akışını yönetmek için kullan. Basit tek adımlı işlerde tetikleme."
---

# T3 Orkestrasyon ve Adaptif Yönlendirme (V4.5)

- **Yürütme Desenleri (`v4ctl route` / [routing_policy.json](../../v4/config/routing_policy.json)):**
  - **DETERMINISTIC:** Python/Git/`fastsh`/`rtk`/`ruff`/`ast-grep`/`gitleaks`/`osv-scanner`/MATLAB yeterliyse LLM çağırma.
  - **SINGLE (Varsayılan):** Basit/düşük riskli işi tek modelle, ek reviewer veya Cascade olmadan minimum yeterli reasoning ile çöz.
  - **CASCADE:** Salt okunur uygun işte (veya orta karmaşıklıkta) ekonomik modelden başla (Qwen yazma/implementation işine verilmez); yalnız **kanıt sinyaliyle** (failing test, invalid JSON, missing evidence, overflow, tool hatası, stagnation — model öz-güveni değil!) yükselt. Varsayılan en fazla `1` yükseltme (gerekçeli bütçeyle `2`); açıkça zor işte doğrudan `neon`'a git.
  - **CRITIQUE:** Yüksek/kritik riskte bir üretici + tek bağımsız izinli reviewer kullan; deterministik test yeterliyse ayrı LLM judge açma; doğrulayıcı yoksa sonucu `UNVERIFIED` işaretle.
- **Root Model Stickiness & Per-Step:** Aktif Supervisor ana sohbetin sahibi kalır; worker'lar ana sohbeti devralmaz. T3 root model seçimi per-turn değişmez; yalnız alt görev (`delegate_task`) ve lokal Qwen adımlarında [context_pack.py](../../v4/core/context_pack.py) delta bağlamıyla model/reasoning seçilir.
- **Model ve Reasoning Sınırları:** `gemini-4-hydrogen` ve `gemini-4-neon` `thought_level` = `low|medium|high|xhigh`; `gemini-4-carbon` yalnız `low|medium|high` (`xhigh` yok). Codex altında `reasoningEffort` = `low..ultra`. Qwen `thinking=false` sabit kalır. Her görevde yeterli en düşük düzeyi seç; kullanıcı ayarını izinsiz değiştirme.
- **Paralel & Worktree:** **PARALLEL** yalnız çakışmayan bağımsız işlerde kullanılır; dosya başına tek yazar tut. T3 native worktree yalnız büyük bağımsız yazma işlerinde açılır; binary dosyada tek yazar korunur.
- **Health, Kota & Değişmez Politika:** Arka arkaya hata/rate-limit veren sağlayıcıya cooldown uygula; başarısızlıkta yasaklı sağlayıcıya düşme. **Strict Codex Quota Preservation:** Aktif Supervisor Gemini ise Codex'e (`codex` / `gpt-*`) `delegate_task`, fallback, escalation, review, judge veya arka plan çağrısı kesinlikle yasaktır.
- **Teslim & Gözlem:** Yardımcıya asgari bağlam ver; kısa `PASS/FAIL/BLOCKED/UNVERIFIED` ve kanıt yolları iste. Haftalık öğrenme raporu için `v4ctl weekly-report` kullan. Ölçülebilir iteratif hedeflerde [goal-driven-development](../goal-driven-development/SKILL.md) skill'ini kullan.
