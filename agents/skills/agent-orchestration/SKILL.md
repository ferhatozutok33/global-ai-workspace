---
name: agent-orchestration
description: "T3 Code'da kapsamlı veya paralel işleri alt görevlere bölmek, DETERMINISTIC/SINGLE/CASCADE/CRITIQUE yönlendirmesi, Antigravity (Hydrogen/Neon/Carbon) ile lokal Qwen arasında model/reasoning seçimi, worktree ve kota/devir akışını yönetmek için kullan. Basit tek adımlı işlerde tetikleme."
---

# T3 Orkestrasyon ve Adaptif Yönlendirme (V4.5)

- **Yürütme Desenleri (`v4ctl route` / [routing_policy.json](../../v4/config/routing_policy.json)):**
  - **DETERMINISTIC:** Python/Git/`fastsh`/`rtk`/`ruff`/`ast-grep`/`gitleaks`/`osv-scanner`/MATLAB yeterliyse LLM çağırma.
  - **SINGLE (Varsayılan):** Basit/düşük riskli işi tek modelle, ek reviewer veya Cascade olmadan minimum yeterli reasoning ile çöz.
  - **CASCADE:** Salt okunur uygun işte (veya orta karmaşıklıkta) ekonomik modelden başla (Qwen yazma/implementation işine verilmez); yalnız **kanıt sinyaliyle** (failing test, invalid JSON, missing evidence, overflow, tool hatası, stagnation — model öz-güveni değil!) yükselt. Varsayılan en fazla `1` yükseltme (gerekçeli bütçeyle `2`); açıkça zor işte doğrudan `neon`'a git.
  - **CRITIQUE:** Anlamlı kod işlerinde aşağıdaki standart denetim kuralını uygula. Yüksek riskte gerektiğinde bağımsız uzman incelemesi ekle. Gerekli doğrulama yapılamadıysa sonucu `UNVERIFIED` işaretle.
- **Supervisor ve worker rolleri:** Düz Neon High ve Codex ana seçenekler, Native Orchestrator alternatiftir. Kullanıcının seçtiği supervisor korunur. Varsayılan uygulayıcı Hydrogen Medium, karmaşık analiz ve uzman denetimi için Neon High, gerekçeli istisnada Carbon. Astra ve Codex worker izinleri global politikaya tabidir. Alt görevlerde [context pack](../../v4/core/context_pack.py) ile asgari bağlam ve yeterli reasoning kullan.
- **Model ve Reasoning Sınırları:** `gemini-4-hydrogen` ve `gemini-4-neon` `thought_level` = `low|medium|high|xhigh`; `gemini-4-carbon` yalnız `low|medium|high` (`xhigh` yok). Codex altında `gpt-6.3-astra` dahil `reasoningEffort` = `low..ultra` (varsayılan `low`). Qwen `thinking=false` sabit kalır. Her görevde yeterli en düşük düzeyi seç; kullanıcı ayarını izinsiz değiştirme.
- **Standart bağımsız kod denetimi — DeepSeek V4.1 Flash Free High:**
  - Supervisor ve uygulayıcı kim olursa olsun, tamamlanan anlamlı kod paketini, birleştirilmiş işi veya sürüm checkpoint’ini `delegate_task` ile denetlet. Küçük dosya değişikliklerini tek tek ve aynı revizyonu aynı kapsam için yeniden denetletme.
  - Yalnız `opencode/deepseek-v4.1-flash-free` kullan (`options: { variant: "high" }`, `role: "review"`, `interactionMode: "plan"`). Denetim salt okunurdur. Yalnız paylaşımına izin verilen asgari diff’i, gereksinimi, ilgili kaynak kesitlerini ve test kanıtını ver. Dosya/satır ve yeniden üretilebilir kanıt iste.
  - Karmaşık veya kritik işlerde gerektiğinde DeepSeek’e ek olarak Astra, Neon veya uygun bir uzmanı görevlendir. Mevcut Codex/Astra izinlerini uygula. Mümkünse denetçilere ilk incelemede birbirlerinin bulgularını gösterme. Supervisor bulguları birleştirir, tekrarları ayıklar, deterministik olarak doğrular ve düzeltmeleri yönetir. Kritik düzeltmelerden sonra etkilenen kapsamı yeniden doğrula.
  - Basit değişikliklerde, gerekli veri dış sağlayıcıyla paylaşılamıyorsa veya ücretsiz model erişilemezse DeepSeek denetimini atla. Ücretli fallback, bakiye yükleme ve ödeme yasaktır. Gerçek çağrıyı `W:` sayacına `OC-H×1` olarak yaz. Yalnız doğrulanmış bulguların aktarımını 18 Aralık gözlem penceresi sonrasında [V4 Learning planı](../../memory/01_Projects/AI_Workspace_V4.md) kapsamında değerlendir.
- **Native Antigravity Orchestrator (`Orchestrator (Neon)` / `(Carbon)` / `(Argon)`):**
  - Tek oturumda dahili Planner + Executor (varsayılan Hydrogen) işbirliğiyle çalışır ve T3'te ayrı `thought_level` parametresi almaz (`Argon` resmî planda yalnız Enterprise).
  - **Rutin işte harici Hydrogen açma:** Native Orchestrator aktifken dahili Executor'ın yapabileceği rutin kodlama, arama, düzenleme, test ve dokümantasyon için harici `gemini-4-hydrogen` worker başlatma; mükerrer planlama ve gereksiz context aktarımından kaçın.
  - **İç içe orkestrasyon & uzman delegasyonu:** Orchestrator içinden başka bir Orchestrator başlatma. Harici T3 `delegate_task` yalnız gerçek paralel/bağımsız iş, ayrı worktree, standart kod denetimi, bağımsız uzman incelemesi veya **kullanıcının açık izni/talebiyle** `gpt-6.3-astra` / Codex uzman delegasyonu gerektiğinde açılır.
  - **Raporlama ayrımı:** Dahili planner↔executor geçişleri `W:` sayacına dahil edilmez (`W:` yalnız gerçek harici T3 `delegate_task` worker çağrılarını sayar); Supervisor seçimi kullanıcıya aittir.
- **Worktree:** Bağımsız büyük yazma işinde T3 worktree izolasyonu kullan. Dosya başına tek yazar tut, özellikle binary dosyalarda.
- **Delegasyon, bağlam ve cache:**
  - Basit işi doğrudan yap. Yalnız çakışmayan bağımsız işleri paralelleştir. Delegasyonun cold-start maliyeti sağlayıcı ve bağlama göre değişir. Çalışma planını veya yapılmış analizi worker’a yeniden yaptırma.
  - **T3 delegation:** Alt görev ve bağımsız yeniden inceleme için `delegate_task` kullan. Delegeleri `t3_thread_send` ile yeniden kullanma. Alt ajanlar, görevleri açıkça istemedikçe alt ajan başlatmaz.
  - Worker’a yalnız hedef diff veya satırlar, görev, kabul ölçütü ve ilgili taze kanıtı ver. Supervisor aynı kaynak dilimini ve deterministik sonucu ilgili revizyon değişmedikçe yeniden kullansın. Büyük çıktılar için [context-optimization](../context-optimization/SKILL.md) kullan.
- **Health ve kota:** Arka arkaya hata/rate-limit veren sağlayıcıya cooldown uygula. Codex worker ve arka plan kuralları için global AGENTS.md politikasını uygula; otomatik fallback yapma.
- **Teslim & Gözlem:** Yardımcıya asgari bağlam ver; kısa `PASS/FAIL/BLOCKED/UNVERIFIED` ve kanıt yolları iste. Haftalık öğrenme raporu için `v4ctl weekly-report` kullan. Ölçülebilir iteratif hedeflerde [goal-driven-development](../goal-driven-development/SKILL.md) skill'ini kullan.
