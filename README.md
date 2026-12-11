# Global AI Workspace V4 (Portable Template)

Taşınabilir, modelden bağımsız **Şef–İşçi çoklu-ajan orkestrasyonu**, **Second Brain (PARA + SQLite FTS5 hafıza)**, **9 Global Skill**, **deterministik CLI/güvenlik araçları (`ruff`, `ast-grep`, `gitleaks`, `osv-scanner`, `rtk`, `fastsh`)** ve **Kanban / Goal / Telemetry** altyapısı.

> **Not:** Bu depo herhangi bir ağır lokal LLM ağırlığı (Qwen3.5 / Qwen4 vb.), kişisel proje dosyası veya özel API anahtarı içermez. İsteyen kullanıcı lokal model (Ollama) bağlayabilir veya doğrudan bulut Şef–İşçi hiyerarşisiyle kullanabilir.

## İçindekiler

- `codex/AGENTS.md` — Şef (Codex / Gemini Supervisor), işçi delegasyonu (`gemini-4-hydrogen` / `gemini-4-neon`), **Strict Codex Quota Preservation**, minimum kaynak politikası ve doğrulama kuralları.
- `agents/skills/` — 9 küresel skill:
  - `agent-orchestration`, `project-bootstrap`, `project-memory`, `goal-driven-development`, `independent-review`, `testing-and-validation`, `context-optimization`, `deep-research`, `local-inference-optimization`
- `agents/memory-template/` — Boş Second Brain (PARA klasör iskeleti + `INDEX.md`, `DASHBOARD.md`, `INBOX.md`, `HANDOFF_TEMPLATE.md`).
- `agents/v4/` — V4 çekirdeği (`cli.py` / `v4ctl`, `core/kanban.py`, `core/routing.py`, `core/goal_loop.py`, `core/memory_index.py`, `core/security_scan.py`, `core/static_scan.py`, `core/telemetry.py`, `core/sandbox.py`, `core/worker.py`).
- `agents/TOOL_REGISTRY.md` — Kurulu araç envanteri.
- `setup.ps1` — Tek komutlu Windows kurulum betiği.

## Hızlı Kurulum (Windows PowerShell)

```powershell
git clone <YOUR_REPO_URL> global-ai-workspace
cd global-ai-workspace
powershell -ExecutionPolicy Bypass -File .\setup.ps1
```

Kurulumdan sonra yeni bir terminal açıp doğrulayın:

```powershell
v4ctl status
v4ctl mem-audit
v4ctl project-add --id demo --path C:\path\to\project
```

## Opsiyonel Araçlar (`fastsh` ve `rtk`)

- **`fastsh` MCP:** T3 Code / Codex ayarlarından `fastsh` MCP sunucusunu ekleyerek kompakt çıktı ve oturum araçlarını kullanabilirsiniz.
- **`rtk` (Rust Token Killer):** Komut çıktılarını sıkıştırarak token tüketimini azaltmak için `rtk.exe` ikilisini `%USERPROFILE%\.agents\bin\rtk.exe` konumuna koyabilirsiniz.
- **Lokal Worker (Opsiyonel):** Lokal model kullanmak isterseniz Ollama kurup `v4_config.json` içindeki `provider` alanını kendi modelinize göre ayarlayabilirsiniz; istemezseniz tüm deterministik araçlar, Second Brain (`mem-search` / `mem-audit`), Kanban, güvenlik taramaları (`sec-gitleaks` / `sec-osv`) ve Şef–İşçi kuralları tek başına çalışır.
