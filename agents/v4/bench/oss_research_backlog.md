# Open Source Research Backlog (Curated, On-Demand Only)

Politika: Sürekli arka plan internet taraması, otomatik paket güncellemesi veya gözetimsiz bulut çağrısı yapılmaz. Mevcut araçların (MATLAB R2026b, Fusion MCP/API, Playwright CLI, `sci-eng` venv, Ruff, ast-grep, RTK, Fastsh, Gitleaks, OSV-Scanner) yeterli olduğu yerde yeni framework kurulmaz.

| Aday / Kaynak | Lisans | Çözülen Problem | Karar | Sınırlama / Not |
|---|---|---|---|---|
| **GitHub Copilot Fusion** (Blog & Docs) | Tescilli (kavram uyarlaması) | `SINGLE`/`CASCADE`/`CRITIQUE`, root model stickiness, cache-aware routing | **METHODOLOGY ADOPTED** | `routing_policy.json` + `AdaptiveRouter`; T3 root model per-turn değiştirilemez, yalnız alt görevler yönlendirilir |
| `lm-sys/RouteLLM` | Apache-2.0 | Cost-quality routing, offline preference eval | **METHODOLOGY ADOPTED (No ML Router)** | Ağır BERT/matrix-factorization classifier + proxy sunucusu kurulmadı; deterministik karar tablosu kullanıldı |
| `stanford-futuredata/FrugalGPT` | Apache-2.0 | Bounded Cascade ve maliyet-kalite dengesi | **METHODOLOGY ADOPTED** | Soğuk başlangıç eğitim verisi gerektirir; V4.5'te varsayılan `max_escalations=1` ile uyarlandı |
| `automix-llm/automix` | Apache-2.0 | SLM taslak → doğrulama → yükseltme | **METHODOLOGY ADAPTED** | Öz-doğrulama gürültülü olduğundan LLM güveni yerine `evaluate_escalation_evidence` (gerçek test/JSON/tool sinyalleri) kondu |
| `ynulihao/LLMRouterBench` | CC BY 4.0 | Çoklu strateji offline router kıyaslaması | **METHODOLOGY ADOPTED** | Harici 33-model benchmark'ı aboneliklerimize doğrudan taşınmaz; yalnız kendi `telemetry.jsonl` gözlemlerimizde `evaluate_routing_offline` koşulur |
| `dennisonbertram/llm-model-routing-benchmark` | Apache-2.0 / MIT | Offline counterfactual routing analizi | **METHODOLOGY ADOPTED** | Gözlemlenmemiş alternatif modeller için sahte başarı varsayımı yapılmaz (`unobserved_counterfactual`) |
| `gepa-ai/gepa` | MIT | Doğal dil trace yansıtmalı / actionable feedback optimizasyonu | **METHODOLOGY ADOPTED (Frozen 7d)** | İlk 7 gün otomatik prompt/profil mutasyonu kapalıdır; yalnız doğrulanmış örnekler `qwen_learning.jsonl`'a yazılır |
| `stanfordnlp/dspy` | MIT | Bildirimsel imzalar ve metrik odaklı optimizasyon | **DEFER (No Full Framework)** | Mevcut JSON Schema + `skills_loop.py` + `holdout_eval.py` yeterli |
| `gitleaks/gitleaks` (`v8.30.1`) | MIT | Dosya ve Git geçmişi secret sızıntısı | **INSTALLED & VERIFIED** | On-demand `v4ctl sec-gitleaks` (`--redact=100`); sıfır idle servis |
| `google/osv-scanner` (`v2.7.1`) | Apache-2.0 | Lockfile/manifest CVE taraması | **INSTALLED & VERIFIED** | On-demand `v4ctl sec-osv` (`--offline --no-call-analysis=all`); PyPI DB `36.87 MB` |
| `google/skill-reach` | Apache-2.0 | Skill tetiklenme ve çakışma denetimi | **METHODOLOGY ADOPTED** | Canlı probe ve embedding paketi kota/bağımlılık nedeniyle **DEFER** |
| `ahmtsahin/agent-context-bench` | OSS | `AGENTS.md`/skill context bloat denetimi | **METHODOLOGY ADOPTED** | `bench/audit_workspace.py` içinde çalışıyor |
| `Aider-AI/aider` (`repomap.py`) | Apache-2.0 | Bütçeli yapısal kod haritası | **METHODOLOGY ADOPTED** | Tam `tree-sitter` çok-dilli kurulum **DEFER** |
| `microsoft/LLMLingua` | MIT | Ağır ML prompt sıkıştırma | **REJECTED / DEFER** | 6 GB VRAM bütçesi nedeniyle ek model yüklenmez |
| `rohitg00/agentmemory` / `cocoindex-code` | OSS | Sürekli vektör/AST indeksleyici | **REJECTED** | Sıfır idle daemon politikasına aykırı |
| `avenoxai/avenoxbeyin` (`V3.25.1`) | MIT | FTS5 Markdown indeks, deterministik link/güncellik denetimi, fail-closed gizli not filtresi | **IMPLEMENTED (`core/memory_index.py` + `worker.py`/`scheduler.py`/`cli.py`)** | Tam kurulum/hook/daemon reddedildi; 3 yöntem `core/memory_index.py` + `v4ctl mem-search|mem-audit` ve `context_pack.py` → `worker.py`/`scheduler.py`/`cli.py` runtime hattına bağlandı |
| `redhat-et/ripwire` (`v0.7.3`) | Apache-2.0 | Çok-dilli sıfır-bağımlılıklı blast radius, `--for` görev merceği ve `--callers` analizi | **INSTALLED & VERIFIED (On-Demand CLI)** | `%USERPROFILE%/.agents/bin/ripwire.exe` (SHA-256 + Defender 0 tehdit); MCP/daemon kapalı, 0 idle süreç |
| `steveyegge/beads` (`v1.4.2`) | MIT | Çok oturumlu görev bağımlılık grafı (DAG) | **DEFER (Methodology Candidate)** | İkinci tracker kurulmadı; gelecekte gerekirse hafif `depends_on`/`blocked_by` alanı olarak değerlendirilir |
| `atlassian-labs/mcp-compressor` (`v0.40.5`) | Apache-2.0 | Çok tool'lu MCP şema sıkıştırma | **DEFER** | Hazır Windows binary yok; global MCP sayısı 2 ile sınırlı olduğundan şimdilik gereksiz |
| `thu-nics/AKV` / `humanlayer` | OSS | Prefix-cache dostu prompt sıralaması | **METHODOLOGY ADOPTED** | `worker.py` `effective_prompt` sabit görev başa / değişken `context_pack` sona sırasıyla düzenlendi |
| **CAD / FEM / Control / Visual Backlog** | — | Çoklu fizik/FEM (CalculiX/FEniCSx) veya FFmpeg/OpenCV video diff | **DEFER (Need-Based)** | Mevcut MATLAB + Fusion + `sci-eng` (`control`, `scipy`, `sympy`, `pint`, `uncertainties`) + Playwright yeterli; gerçek proje ihtiyacı doğana dek kurulmaz |

## 18 Aralık 2026 Sonrası Yüksek Öncelikli Hafıza/Context Backlog’u (`avenoxbeyin` Yöntem Adayları)

1. **On-demand SQLite FTS5 tabanlı Markdown hafıza ve pasaj indeksi** (`context_pack.py` içine uyarlama).
2. **Deterministik hafıza güncelliği, tarih, revizyon ve kırık link ön-denetleyicisi** (`memory_curator` öncesi ön-kontrol).
3. **Fail-closed `private`/`gizli` bilgi filtresi ve proje bazlı retrieval izolasyonu**.

**Zorunlu uygulama kısıtları:**
- Mevcut Markdown hafızası tek doğruluk kaynağı olarak kalır; SQLite yalnızca hash/revizyon doğrulamalı, yeniden oluşturulabilir türetilmiş indeks olur.
- Kaynak dosya, satır ve revizyon bilgileri korunur; arama yetersiz kalırsa mevcut hedefli okuma yöntemi kullanılır.
- Gizli notlar indeksleme, retrieval, cache ve log katmanlarında korunur; kalite/güvenilirlik/kapsam token tasarrufu uğruna azaltılmaz.
- Yeni arka plan servisi, embedding modeli, MCP veya ikinci hafıza sistemi oluşturulmaz; Gemini supervisor altında Codex kesinlikle çağrılmaz.

### Günlük Hafıza Derleyicisi (18 Aralık Sonrası Backlog — YouTube `sRCTOxc4658` & `PROJECT-WORKFLOW.md` İlhamlı)

- **Kapsam:** Oturum sonunda yapılandırılmış kısa sonuç kaydı, `04_Daily/` günlük çalışma özeti, gün boyunca öğrenilen **doğrulanmış** bilgilerin model çıkarımlarından ayrıştırılması, tekrarlanan/eski/çelişen kararların tespiti ve kaynak/kanıt bağlantılarının korunması (`context_pack.py`, `memory_index.py` ve `memory_curator` üzerine uyarlanacak).
- **Yürütme kuralı:** Öncelikle deterministik Python yöntemleri (tarih/revizyon/link/hash denetimi) kullanılır; düşük riskli özetlemede yalnızca mevcut lokal Qwen (`max_concurrent=1`) değerlendirilir. Qwen'in doğrulanmamış çıkarımları asla otomatik kalıcı gerçek olarak kaydedilmez; `auto_mutation_enabled: false` ve mevcut kullanıcı/Supervisor onay kapısı korunur; gereksiz Codex veya Gemini çağrısı oluşturulmaz.

## Faz A+B Kapanış & Ertelenen İşler Durumu (18 Aralık 2026)

| Bileşen | Tamamlanan (IMPLEMENTED) | Ertelenen (DEFERRED — Phase 1+) |
|---|---|---|
| **FTS5 Bellek İndeksi** | `core/memory_index.py` + `v4ctl mem-search\|mem-audit` + `context_pack.py` → `worker.py`/`scheduler.py`/`cli.py` runtime bağlantısı kurulu ve testli | Oturum sonu günlük hafıza derleyicisi |
| **Provider-Normalized Token Accounting** | `summarize_antigravity_transcript`, `summarize_codex_rollout`, `summarize_opencode_session` (`core/telemetry.py`) | Doğal review görevleri üzerinden kompakt closure bundle verimlilik ölçümü |
| **Context Pack & Doc Intel** | Taşınabilir `Path.home()` yolları ve mevcut deterministic analiz araçları | Otomatik FTS5 pasaj enjeksiyonu ve gelişmiş doküman öğrenme döngüsü |
| **Qwen Learning & Optimizasyon** | 7 günlük `COMPLETED` baseline (`auto_mutation_enabled: false`) ve Phase 1 runtime (`context_pack`, `doc_intel`, `memory_index`, `evidence/coverage`, `JSON parser` **IMPLEMENTED**; `enable_learning_hints: false` **DORMANT/GATED**) | Phase 2 ortak öğrenme döngüsü, Qwen4 / Inference Optimization V2 ve temiz sıralama-bağımsız A/B kanıtı sonrası öğrenme aktivasyonu |

## Phase 2 Ortak Öğrenme Döngüsü Planı (Yeni Altyapı/Daemon Yok)

- **Tek kanonik kaynak:** Doğrulanmış teknik bulgular, kararlar ve dersler proje Markdown'ında veya Obsidian `06_Lessons/` altında tek kanonik kayda bağlanır (kopyalama yok).
- **Ortak giriş kaynakları:**
  1. **Bulut ajanları (Antigravity Hydrogen/Neon, kullanıcı açık izniyle Codex/Astra):** Yalnız deterministik kanıtlı (`file:line`, test/ölçüm sonucu, proje + revizyon) doğrulanmış bulgular.
  2. **DeepSeek Free High (`opencode/deepseek-v4.1-flash-free`):** Bağımsız `PASS`/`FAIL` denetim bulguları; doğrulandıktan sonra aynı kanonik kayda bağlanır, reddedilen/FP bulgular yalnızca negatif filtreye gider.
  3. **Görsel deneyimler (`type: visual_lesson`):** Kullanıcı tercihi, ajan değerlendirmesi ve ölçülmüş performans ayrı alanlarda tutulur; projeye özgü tercihler otomatik global kurala dönüşmez.
- **Kontrollü Qwen aktarımı (`qwen_learning.jsonl` / `feedback_memory.json`):** `enable_learning_hints: false` ve `auto_mutation_enabled: false` varsayılan kalır. Yalnız `VERIFIED`, genellenebilir, proje kapsamı uyumlu, holdout/overflow/rejected içermeyen ve kaynak kanıtlı kayıtlar `select_verified_learning_hints()` ile seçilir; aktivasyon için arm-sıralaması döndürülmüş, RAM-izole A/B holdout üzerinde anlamlı kalite/token kazanımı zorunludur.

### Hermes Agent Araştırma Değerlendirmesi (`NousResearch/hermes-agent` — Phase 2A)

| Mekanizma | Karar | Gerekçe / Uyarlama |
|---|---|---|
| **Bounded Curated Memory** (`MEMORY.md` ~2,200 char sınırı) | **ADAPTED** | `search_lessons()` içinde `max_lessons=3`, `max_total_chars=2200` ile tüm hafızanın prompt'a dolması önlendi |
| **Declarative Memory vs FTS5 Full Recall** (`session_search`) | **ALREADY ALIGNED** | Kanonik Markdown (`06_Lessons/`) tek doğruluk kaynağı; SQLite FTS5 (`core/memory_index.py`) türetilmiş/yeniden oluşturulabilir indeks |
| **Write Approval & Lifecycle Status** (`active`/`superseded`/`archived`) | **ADAPTED** | `verified=true` + `status=active` fail-closed filtre; `superseded`/`contradicted`/`deprecated`/`archived`/`unverified` dışlandı; `auto_mutation_enabled: false` korundu |
| **Tam Hermes Agent kurulumu / gateway / cron daemon** | **REJECTED** | Sıfır idle daemon ve tek orkestrasyon politikasına aykırı |
| **Otomatik `background_review` (her tur forked LLM)** | **REJECTED** | Token/kota israfı ve onay kapısı ihlali |
| **Otomatik `skill_manage` / DSPy+GEPA mutasyonu** | **DEFERRED (Phase 2B+)** | İzole A/B holdout kanıtı ve açık kullanıcı onayı gerektirir |
