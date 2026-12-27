# Tool Registry (Portable Template)

Bu dosya yerel makinenizde kurulu olan CLI araçlarını, Python ortamlarını, MCP sunucularını ve opsiyonel mühendislik/yaratıcı uygulamalarını takip etmek için şablon olarak kullanılır. Kendi makinenize göre güncelleyebilirsiniz; gizli anahtar, token veya kişisel lisans/hesap bilgisi yazmayın.

## 1. Çekirdek Deterministik CLI Araçları (`~/.agents/bin/` veya `PATH`)

| Araç | Amaç | Kurulum / Durum |
|---|---|---|
| `v4ctl` (`~/.agents/bin/v4ctl.cmd`) | Global AI Workspace V4 kontrol CLI (`status`, `route`, `gate`, `test-select`, `mem-search`, `mem-audit`, `sec-gitleaks`, `sec-osv`) | `setup.ps1` ile otomatik kurulur |
| `ruff` | Hızlı Python lint / format kontrolü | `setup.ps1` ile venv'e ve `~/.agents/bin/` içine kurulur |
| `pytest` | Python birim ve kabul testi koşucusu | `setup.ps1` ile `~/.agents/venvs/sci-eng` içine kurulur |
| `ast-grep` | Yapısal AST kod arama ve refactoring | `setup.ps1` (`winget`) ile opsiyonel |
| `gitleaks` | Gizli bilgi / API anahtarı taraması (`--redact`) | `setup.ps1` (`winget`) ile opsiyonel |
| `osv-scanner` | Bağımlılık CVE güvenlik taraması | `setup.ps1` (`winget`) ile opsiyonel |
| `rtk` *(opsiyonel)* | Uzun CLI/log/git çıktılarını sıkıştırarak token tasarrufu | Manuel: `~/.agents/bin/rtk.exe` (`v1.4.0+`) |
| `ripwire` *(opsiyonel)* | Çok-dilli sıfır-bağımlılıklı blast-radius / `--callers` / `v4ctl test-select` hızlandırıcı | Manuel: `~/.agents/bin/ripwire.exe` (`v0.7.3+`) |

## 2. MCP Sunucuları ve Ajan Sağlayıcıları (T3 Code / Codex / Antigravity)

| Bileşen | Amaç | Not |
|---|---|---|
| **T3 Code** | Çok sağlayıcılı Şef–İşçi orkestrasyon arayüzü | Antigravity (Gemini), Codex ve OpenCode sağlayıcılarını destekler |
| **OpenCode (`opencode/deepseek-v4.1-flash-free`)** | Sıfır ek maliyetli bağımsız salt okunur kod denetimi (`role=review`, `interactionMode=plan`, `variant=high`) | Ücretli fallback kapalı kullanın |
| **`fastsh` MCP** *(opsiyonel)* | Kompakt kabuk çıktısı ve akıllı özetleme | T3 Code / Codex MCP ayarlarından eklenir |
| **`context7` MCP** *(opsiyonel)* | Güncel kütüphane dokümantasyonu sorgulama | T3 Code / Codex MCP ayarlarından eklenir |

## 3. Opsiyonel Lokal Çıkarım ve Ağır Uygulamalar

- **Lokal LLM (Ollama — Opsiyonel):** Lokal salt okunur triage/deney için Ollama kurulabilir (`~/.agents/v4/config/v4_config.json` içinden model adı düzenlenir). Ağır lokal modellerden önce boş RAM ve GPU VRAM'i kontrol edin.
- **Yaratıcı / Mühendislik Araçları (Opsiyonel):** FFmpeg, Remotion, Blender, CAD veya oyun motorları proje bazlı ve ihtiyaç anında kullanılır; sürekli arka plan daemon'ı kurulmaz.

**Çıktı doğruluğu.** Antigravity `PreToolUse` yalnız tanınan tekil etkileşimli komutları RTK’ye yollar. Makine formatı, patch, JSON, yönlendirme, zincir veya kesin kanıt için ham komut kullan. Özet tüm değişiklikleri kanıtlamaz. V4 son iki araç turunu korur. `OBSERVATION_MASKED` görürsen gerekli dosya ve satırları yeniden iste. Bellek eşleşmesi yalnız eksiksiz, aynı revizyonda elenir. Yerel Ollama başlangıcında düşük boş VRAM varsa yalnız aynı modelin `/api/ps` üzerinden doğrulanan belleği hesaba katılır.
