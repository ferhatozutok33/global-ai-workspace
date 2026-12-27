# Orkestrasyon Referansı (On-Demand Detaylar)

Yalnız model reasoning parametreleri, `ReviewCache` CLI veya Native Antigravity Orchestrator ayrıntıları gerektiğinde aç.

## Model Reasoning Sınırları
- `gemini-helium`: `thought_level` = `low|medium|high|xhigh` (katalog varsayılanı `high`; rutin işte `medium`, karmaşık işte `high`).
- `gemini-4-neon`: `thought_level` = `low|medium|high|xhigh`.
- `gemini-4-carbon`: yalnız `low|medium|high` (`xhigh` yok).
- Codex (`gpt-6.3-astra` dahil, yalnız kullanıcı açık izni veya `AGENTS.md` görsel istisnasıyla): `reasoningEffort` = `low..ultra` (izinli görsel istisnada `high`).
- Lokal Qwen (`qwen3.5:4b-q4_K_M`): `thinking=false` sabit; `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_NUM_PARALLEL=1`.
- Tarihsel telemetri/benchmark kayıtlarındaki `gemini-4-hydrogen` adları korunur.

## Native Antigravity Orchestrator (`Orchestrator (Neon)` / `(Carbon)` / `(Argon)`)
- Tek oturumda dahili Planner + Executor ile çalışır; T3'te ayrı `thought_level` almaz (`Argon` Enterprise).
- Dahili Executor'ın yapabileceği rutin kodlama/arama/test için harici `gemini-helium` başlatma; Orchestrator içinden başka Orchestrator açma.
- Harici `delegate_task` yalnız gerçek paralel/bağımsız iş, ayrı worktree, standart kod denetimi, uzman incelemesi veya izinli istisna için açılır.
- Dahili planner↔executor geçişleri `W:` sayacına dahil edilmez (`W:` yalnız gerçek harici T3 `delegate_task` çağrılarını sayar).

## ReviewCache & Bağımsız Denetim Paketi
- Değişmemiş revizyonda herhangi bir T3 projesinden `v4ctl review-cache --base-rev <sha> --diff-hash <hash> --scope <paths>` ile geçerli kaydı kontrol et (`--record-verdict PASS|FAIL --findings-count <n>`, eksik için `--unverified`).
- İlk incelemede yalnız asgari diff, ilgili bağımlılıklar ve taze test kanıtı ver; follow-up'ta yalnız değişen diff, önceki bulgular ve kapanış test çıktısı ver. Denetçilere ilk turda birbirlerinin bulgularını gösterme.
- Gerçek çağrıyı `W:` sayacına `OC-H×1` olarak yaz. Yalnız doğrulanmış bulguların aktarımı [V4 Learning planı](../../../memory/01_Projects/AI_Workspace_V4.md) kapsamında değerlendirilir.

## Komuta Merkezi (Kontrollü Nested Session) Akışı
- **Ne zaman:** Tek sohbette 2+ bağımsız iş (örn. araştırma + video/Three.js + ikinci beyin + farklı proje kodu) veya kullanıcı `"komuta merkezi / nested session"` dediğinde. Tekil/sıralı işlerde `SINGLE` kalır.
- **Akış:** (1) Üst şef işleri çakışmayan parçalara böler ve en ucuz yeterli modelle (`Helium Medium` rutin, `High` karmaşık, izinli görsel istisnada `Astra High`) paralel başlatır; (2) ağır yerel işleri (Blender/Remotion render, Unity, Ollama) tek tek sıraya alır; (3) tamamlanan işi kanıtla denetler, düzeltme gerekirse aynı iş oturumunu `t3_thread_send` ile yerinde *steer* eder (bağımsız kod review'ları her zaman yeni `delegate_task` ile başlar); (4) gereksiz/fazla işleri `task_cancel` ile durdurur ve tüm çıktıları tek özette birleştirir.
