---
name: testing-and-validation
description: "Pytest, birim testi, lint, build, regresyon, sayısal/mühendislik hesabı, simülasyon veya belge kabul ölçütlerini çalıştırıp taze kanıtlarla doğrulamak için kullan."
---

# Test ve doğrulama

Kapsamlı veya riskli mühendislikte [mühendislik doğrulama referansını](references/engineering-verification.md) ihtiyaç kadar oku. Küçük işte mevcut kabul ölçütü ve hedefli test yeterlidir.

1. Kabul ölçütünü, gerçek giriş noktasını ve kontrol koşullarını belirle. Önce proje tarafından tarif edilen mevcut testleri ve protokolleri kullan. Yerel araç veya yeniden kullanılabilir kontrol hattı gerekiyorsa [Global Tool Registry](../../TOOL_REGISTRY.md) içindeki doğrulanmış yöntemi incele. Manifest/lockfile değişikliği veya güvenlik kontrolü gerektiğinde on-demand `v4ctl sec-gitleaks` (`--redact=100`, ham secret aktarmadan) ve `v4ctl sec-osv` (offline CVE taraması) kullan. Belirli bir regresyon riski için gereken ek kontrolü dar tut.
2. Çıktıya uygun kanıt topla. Yazılımda önce kök nedeni bulmadan düzeltme önerme; ilgili test, build, lint veya çalışma zamanı senaryosunu çalıştır ve uygun yazılım hatasında ucuzsa düzeltmeden önce başarısız olan dar bir testle sorunu sabitle. Oyunda temel oynanış, durum geçişi ve gerekiyorsa performansı ölç. Mühendislikte birim, sınır koşulu ve fiziksel tutarlılığı kontrol et; ilgili işlerde uygun hesap ve test araçlarını kullan, fiziksel anlamı ve model varsayımlarını ayrıca değerlendir. Belirsizlik yayılımını model hatasından ayır; sayısal karşılaştırmanın yöntemsel bağımsızlığını değerlendir; MATLAB `-batch`/MCP çıktıları tamamlayıcı kanıttır, tek başına bağımsız doğrulama sayılmaz. Fiziksel test gerekliliği korunur. Dokümanda içerik, hesap, bağlantılar ve teslim biçimini doğrula.
3. Kontrol başına yöntem, girdi, sürüm veya ortam, kabul ölçütü ve gözlemi kaydet. Başarısızlıkta yeniden üretilebilir koşulu, engellenmede çalışmasını önleyen nedeni belirt. Performans karşılaştırmalarında ölçüm kapsamını, hataları, tekrar sayısını ve değişkenliği birlikte raporla. Tekrar eden karmaşık doğrulamada çalıştırma komutunu, kanıtı ve geçici çıktı temizliğini mevcut proje kaydında tut. CAD, hesap, simülasyon ve fiziksel ölçüm ayrı kanıt türleridir. Sonucu geçerli revizyonuyla bağla. Kullanıcı gözetimi ve uygun güvenlik kontrolleri olmadan donanımı enerjilendirme, hareket ettirme, firmware yükleme veya riskli deney başlatma.
4. Teslimden önce güncel tam doğrulama komutunu bu oturumda çalıştır, çıkış kodunu ve tüm çıktıyı okuyup iddiayı karşıladığını doğrula; taze kanıt olmadan "geçti" veya "bitti" deme. Atlanan veya tamamlanamayan kontrolleri açık bırak.

Çıktı, PASS, FAIL, BLOCKED, NOT TESTED ve CONDITIONAL sonuçlarını dayanaklarıyla gösterir. CONDITIONAL ön değerlendirmedir. Nihai fiziksel kabul için gereken gerçek kanıt ve insan onayı ayrıca kapanır.
