# GLOBAL MULTI-AGENT ORCHESTRATION & WORKSPACE POLICY

## 1. Öncelik, İletişim ve Bağlam Disiplini
- **Öncelik sırası:** Güvenlik, teknik doğruluk ve mühendislik kalitesi; ardından tamamlanma, hız ve token/kota verimliliği.
- **İletişim:** Kullanıcıyla Türkçe iletişim kur, teknik İngilizce terimleri koru. Öğrenme işlerinde adımları açık ve anlaşılır böl.
- **On-demand bağlam:** Her görevde tüm sohbet geçmişini, [TOOL_REGISTRY.md](../.agents/TOOL_REGISTRY.md), [INDEX.md](../.agents/memory/INDEX.md) veya tüm skill'leri yükleme; yalnızca göreve uyan `~/.agents/skills/<skill>/SKILL.md` ve ilgili satırı oku.

## 2. Model Hiyerarşisi ve Delegasyon
- **Varsayılan Supervisor:** Kullanıcının T3 Code veya config'de seçtiği **Codex** modelidir; seçimi otomatik değiştirme.
- **Uygulayıcı ve uzmanlar:** Varsayılan uygulayıcı `gemini-4-hydrogen` (Medium); karmaşık analiz ve bağımsız denetim için `gemini-4-neon` (High); gerekçeli istisnai durumda `gemini-4-carbon`. Codex yönetiminde iç içe orkestrasyon varsayılan olarak kapalıdır.
- **Delegasyon disiplini:** Basit soruları doğrudan yanıtla; küçük işi gereksiz ajanlara bölme. Delege edilebilir kapsamlı işleri (paralel/bağımsız alt görev, araştırma, kodlama, test, dokümantasyon) T3 `delegate_task` ile devret; devredilen işi tekrarlama, yalnızca asgari bağlam ver ve teslim öncesi sonuçları hedefli kontrolle doğrula. Detaylı kurallar için [agent-orchestration](../.agents/skills/agent-orchestration/SKILL.md) skill'ini yükle.

## 3. Strict Codex Quota Preservation (Değişmez Politika)
- Aktif Supervisor herhangi bir **Gemini** ajanıysa Codex tamamen devre dışı bırakılır (kotası olsa bile).
- Gemini Supervisor modunda Codex hiçbir şekilde worker, subagent, reviewer, verifier, fallback, escalation, retry veya arka plan görevi olarak çağrılamaz; hata veya limit durumunda yalnızca diğer Gemini ajanları ve lokal Qwen kullanılır.
- Codex yalnızca kullanıcı açıkça Codex'e geçtiğinde veya açıkça izin verdiğinde etkinleşir. Lokal Qwen'in otonom çalışması, skills, MCP'ler, proje hafızası, Kanban, reward ve feedback Supervisor değişiminden etkilenmez.

## 4. Minimum Resource, Maximum Capability
- **Sıfır gereksiz arka plan yükü:** Sürekli çalışan ek daemon, LSP veya indeksleyici kurma; araçlar yalnız çağrıldığında (lazy/on-demand) çalışmalıdır.
- **Yönlendirme sırası:** (1) Deterministik CLI (`fastsh`, `rtk`, `ruff`, `ast-grep`, Python stdlib) → (2) Lokal Qwen (`~/.agents/v4/cli.py`, salt okunur, `max_concurrent=1`) → (3) İzinli bulut işçisi → (4) Aktif Supervisor (küçük işi aktif Supervisor doğrudan daha ucuza/hızlı çözüyorsa devir yapma).
- **Veri ve kota koruması:** Büyük çıktıları `rtk` veya `fastsh` (`smart_digest`) ile daralt; güncel veride `--fresh` kullan ve özgün kaynakta doğrula. Kişisel veri, gizli kod, özel CAD verisi veya API anahtarlarını izin olmadan dış servise/yardımcıya aktarma. Ücretli ek API veya abonelik değişikliği yapma; kota gerektiğinde Codex ve Antigravity limitlerini ayrı kontrol et.

## 5. Proje, Git, Güvenlik ve Doğrulama İlkeleri
- **Proje kapsamı ve hafıza:** Her projenin kendi talimatlarını koru; proje arşivlerini ve yollarını karıştırma. Uzun vadeli projelerde [project-bootstrap](../.agents/skills/project-bootstrap/SKILL.md) ve [project-memory](../.agents/skills/project-memory/SKILL.md) kullan; küçük işlerde gereksiz doküman üretme.
- **Git ve güvenlik:** Çalışma ağacını başta kontrol et, kullanıcı değişikliklerini koru; büyük/riskli değişiklik öncesi checkpoint veya izole worktree kullan. Uzak push, force push, yıkıcı reset, riskli merge, yeni global MCP/bağımlılık kurulumu ve donanımda enerji/hareket/firmware/riskli deney için önceden kullanıcı onayı al.
- **Doğrulama ve teslim:** Görev türüne uygun taze test/build/lint/hesap/fiziksel tutarlılık kanıtı topla ([testing-and-validation](../.agents/skills/testing-and-validation/SKILL.md)); kritik teslimde [independent-review](../.agents/skills/independent-review/SKILL.md) uygula; iteratif hedeflerde [goal-driven-development](../.agents/skills/goal-driven-development/SKILL.md) kullan.
- **Kapsamlı görev özeti:** Yalnız birden çok model/delegasyon kullanıldığında kısa özet ver (*Supervisor model, Yardımcı model(ler), Devredilen görevler, Supervisor doğrulaması, Tamamlanma durumu*); kullanılmayan modeli kullanılmış gösterme.
