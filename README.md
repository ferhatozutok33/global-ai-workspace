# Global AI Workspace V4 (Portable Template)

Taşınabilir, modelden bağımsız **Şef–İşçi çoklu-ajan orkestrasyonu**, **ücretsiz OpenCode DeepSeek V4.1 Flash standart bağımsız denetim katmanı**, **Creative Studio (Remotion / Blender / görsel öğrenme döngüsü)**, **Second Brain (PARA + SQLite FTS5 hafıza)**, **11 Global Skill (Ponytail FULL dahil)**, **deterministik CLI/güvenlik araçları (`ripwire`, `rtk`, `fastsh`, `ruff`, `ast-grep`, `gitleaks`, `osv-scanner`)** ve **Kanban / Decision Gate / ApprovalGrantLedger / Coordination Evals / Goal / Telemetry** altyapısı.

> **Not:** Bu depo herhangi bir ağır lokal LLM ağırlığı, kişisel proje dosyası veya API anahtarı içermez. Doğrudan bulut Şef–İşçi + ücretsiz OpenCode denetim hiyerarşisiyle kullanabilir veya isterseniz opsiyonel lokal model (Ollama) bağlayabilirsiniz.

---

## İçindekiler

- `codex/AGENTS.md` — Global orkestrasyon politikası (`setup.ps1` hem `~/.codex/AGENTS.md` hem de Antigravity/Gemini için `~/.gemini/AGENTS.md` hardlink'ini kurar).
- `agents/skills/` — 11 küresel skill (progressive disclosure ile hafifletilmiş):
  - `agent-orchestration`, `ponytail`, `creative-video-production`, `project-bootstrap`, `project-memory`, `goal-driven-development`, `independent-review`, `testing-and-validation`, `context-optimization`, `deep-research`, `local-inference-optimization`
- `agents/memory-template/` — Boş Second Brain (PARA klasör iskeleti + `INDEX.md`, `DASHBOARD.md`, `INBOX.md`, `HANDOFF_TEMPLATE.md` + `Lesson_Note.md` / `Visual_Lesson_Note.md` şablonları).
- `agents/v4/` — V4.6+ çekirdeği (`cli.py` / `v4ctl`, `core/kanban.py`, `core/routing.py` + `ApprovalGrantLedger`, `core/win_crypto.py`, `core/approval_client.py`, `core/coordination.py`, `core/goal_loop.py`, `core/memory_index.py`, `core/context_pack.py`, `core/security_scan.py`, `core/static_scan.py`, `core/telemetry.py`, `core/sandbox.py`, `core/worker.py`, `broker/` şablonu, `config/routing_policy.json`).
- `agents/TOOL_REGISTRY.md` — Yerel araç envanteri şablonu.
- `setup.ps1` — Tek komutlu, tekrar çalıştırılabilir (idempotent) Windows kurulum betiği.

---

## Adım Adım Kurulum (Windows 10/11)

### 0. Önkoşullar
- **Git** (`git --version`)
- **Python 3.11+** (`python --version`) — yoksa: `winget install Python.Python.3.12`
- **T3 Code** (veya Codex / Antigravity CLI istemcisi)

### 1. Repoyu Klonla ve Kur
PowerShell'de aşağıdaki komutları çalıştırın:

```powershell
git clone https://github.com/ferhatozutok33/global-ai-workspace.git
cd global-ai-workspace
powershell -ExecutionPolicy Bypass -File .\setup.ps1
```

**Kurulum seçenekleri:**
- Mevcut `AGENTS.md` dosyanızın üzerine yazmak ve Gemini hardlink'ini yenilemek için:
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\setup.ps1 -ForceOverwriteAgentsMd
  ```
- `winget` ile opsiyonel CLI araç (`ast-grep`, `gitleaks`, `osv-scanner`) kurulumunu atlamak için:
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\setup.ps1 -SkipToolInstall
  ```

> `setup.ps1` mevcut `~/.agents/memory/` klasörünüzü ve `v4/state/` verilerinizi asla silmez veya üzerine yazmaz.

### 2. Kurulumu Doğrula
**Yeni bir PowerShell penceresi açın** (güncel `PATH` için) ve şu komutları çalıştırın:

```powershell
v4ctl status
v4ctl mem-audit
fsutil hardlink list "$env:USERPROFILE\.codex\AGENTS.md"
```

Beklenen sonuç:
- `v4ctl status` JSON durum çıktısı verir.
- `v4ctl mem-audit` Second Brain Markdown dosyalarını hatasız tarar.
- `fsutil hardlink list` çıktısında hem `\.codex\AGENTS.md` hem `\.gemini\AGENTS.md` görünür.

### 3. İlk Projeni Kaydet
```powershell
v4ctl project-add --id benim-projem --path C:\yol\proje-klasoru
```

### 4. T3 Code ve Opsiyonel Araçları Bağla
1. **T3 Code Sağlayıcıları:** `Settings → Providers` altında kullandığınız sağlayıcılarla oturum açın (Antigravity / Codex). Yeni oturumlar `~/.codex/AGENTS.md` ve `~/.gemini/AGENTS.md` politikasını otomatik alır.
2. **Ücretsiz Bağımsız Kod Denetimi (`OpenCode` — Önerilen):**
   - `@opencode/cli` (`>= 2.0.18`) kurun ve T3 Code `Settings → Providers → OpenCode` üzerinden etkinleştirin.
   - `opencode/deepseek-v4.1-flash-free` (`variant: high`, `role: review`, `interactionMode: plan`) modeliyle sıfır ek API maliyetiyle salt okunur kod denetimi çalıştırabilirsiniz (ücretli fallback kapalı).
3. **`fastsh` MCP *(opsiyonel)*:** T3 Code / Codex MCP ayarlarından ekleyerek kompakt komut çıktısı ve oturum araçlarını kullanabilirsiniz.
4. **`rtk` (`v1.4.0+`) & `ripwire` (`v0.7.3+`) *(opsiyonel)*:** Uzun CLI/git çıktılarını sıkıştırmak için `rtk.exe`, çok-dilli blast-radius/çağırıcı analizi ve `v4ctl test-select` için `ripwire.exe` dosyasını `%USERPROFILE%\.agents\bin\` konumuna koyabilirsiniz.
5. **Lokal Worker (Ollama) *(opsiyonel)*:** Lokal model kullanmak isterseniz Ollama kurup `~/.agents/v4/config/v4_config.json` içindeki `provider` / model ayarını kendi donanımınıza göre güncelleyebilirsiniz (6 GB VRAM'li GPU'larda `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_NUM_PARALLEL=1` önerilir). Lokal model kurmasanız bile tüm deterministik araçlar, Second Brain (`v4ctl mem-search` / `mem-audit`), Kanban, güvenlik taramaları (`sec-gitleaks` / `sec-osv`), diff-scoped test seçimi (`v4ctl test-select`) ve bulut Şef–İşçi akışları eksiksiz çalışır.

---

## Sık Karşılaşılan Sorunlar

- **`v4ctl` komutu tanınmıyor:** Kurulumdan sonra mevcut terminali kapatıp **yeni bir terminal** açın. Hâlâ görünmüyorsa `%USERPROFILE%\.agents\bin` yolunun Kullanıcı `PATH` değişkeninde olduğunu doğrulayın.
- **`python` bulunamadı:** Python 3.11+ kurarken **"Add python.exe to PATH"** seçeneğini işaretleyin ve yeni terminal açın.
- **PowerShell script engeli:** Komutu yukarıdaki gibi `powershell -ExecutionPolicy Bypass -File .\setup.ps1` biçiminde çalıştırın.
- **Mevcut `AGENTS.md` güncellenmedi:** Kurulum mevcut kurallarınızı korumak için üzerine yazmaz; güncellemek için `-ForceOverwriteAgentsMd` bayrağını ekleyin.
