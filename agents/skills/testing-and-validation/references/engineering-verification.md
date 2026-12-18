# Mühendislik kararları ve doğrulama

Risk ve proje aşaması gerektirdiğinde bu notu kullan. Küçük değişiklik için ilgili kabul ölçütü, kısa hesap ve hedefli test yeterli olabilir. Eski projede mevcut revizyonu ve bir sonraki karar noktasını bul.

## Karar noktasına göre kanıt

- **Kapsam ve ön tasarım (PDR).** Kullanıcı, danışman veya teknik belgeden gelen gereksinimi, kaynağını, kabul ölçütünü ve açık varsayımları kaydet. Alternatifleri işlev, maliyet, üretilebilirlik, arayüz ve risk açısından karşılaştır.
- **Detay tasarım ve CDR.** Çizim, model ve BOM revizyonlarını eşleştir. Boyutlar, birimler, koordinat eksenleri, tolerans zinciri, kuvvet/enerji yolu ve komşu alt sistem etkilerini incele. Kritik risk için neden, etki, nitel önem, önlem, sahip, test ve açık durum içeren mevcut kaydı kullan. FMEA puanlarını ölçeksiz veya dayanaksız üretme.
- **Entegrasyon ve TRR.** Kurulu revizyonu, test düzeneğini, güvenli başlangıcı, araç ve kalibrasyonu, kabul kriterini, ham veri yerini ve durdurma koşulunu teyit et. Belirleyici önkoşul eksikse BLOCKED kaydet. Enerji verme, motor hareketi, firmware yükleme veya riskli donanım deneyinde kullanıcı gözetimi ve uygun güvenlik kontrolü gerekir.
- **V&V ve kabul.** Verification, gereksinimin karşılandığını gösterir. Validation, çözümün hedef kullanımda işe yaradığını gösterir. Bir CAD dosyası veya başarılı simülasyon kendi kapsamı için kanıttır. Montaj, üretilebilirlik, fiziksel performans ve güvenlik için ilgili fiziksel kanıtı ve gereken insan onayını al.

## İzlenebilir sonuç

Varsa mevcut matrisi veya günlüğü kullan. Gerekli alanlar: ID, gereksinim ve kaynak, kabul kriteri, alt sistem, tasarım/revizyon, yöntem ve koşullar, sonuç, kanıt yolu ve tarih, açık konu ve sonraki adım. Üreticinin bir özelliğini, varsayımı veya ekip hedefini onaylı dış gereksinim olarak yazma.

| Durum | Anlamı |
| --- | --- |
| PASS | Geçerli kanıt kabul ölçütünü karşılıyor. |
| FAIL | Geçerli kanıt kabul ölçütünün karşılanmadığını gösteriyor. |
| BLOCKED | Gerekli girdi, araç, erişim veya test önkoşulu eksik. |
| NOT TESTED | Doğrulama henüz çalıştırılmadı. |
| CONDITIONAL | Sınırları ve varsayımları yazılmış ön değerlendirme. |

## Hesap, model ve ölçüm

1. Bilinenleri, eksikleri, kaynak sürümünü, koordinat sistemini, birimleri, yükleri ve sınır koşullarını yaz. Hassasiyeti kaynak doğruluğuyla sınırla. Kararı belirleyen bir girdi eksikse talep et veya geçerli parametre aralığıyla koşullu sonuç ver.
2. Formülün geçerlilik alanını, boyut tutarlılığını, işareti ve fiziksel sınır durumunu kontrol et. Gerektiğinde Pint ile birimleri, SymPy ile analitik ifadeyi, pytest/Hypothesis ile davranışı doğrula; fiziksel anlamı ve modeli ayrıca değerlendir. python-control ve SciPy karşılaştırmasında ortak algoritmaların bağımsızlığı sınırlayabileceğini gözet; MATLAB `-batch`/MCP ise tamamlayıcı sayısal kontrol olarak kullanılır, bağımsız doğrulama yerine geçmez. Sayısal çözümde gerekli toleransı, adımı veya yakınsamayı kontrol et.
3. Kritik girdiler için duyarlılık ara; uygun olduğunda uncertainties veya sayısal yöntemlerle belirsizliği yay ve dağılım ile korelasyon varsayımlarını belirt. Ölçümün kalibrasyon/çözünürlük ve tekrar saçılımını model varsayımı, sayısal hata ve giriş belirsizliğinden ayır; model hatasının belirsizlik yayılımıyla otomatik belirlenmediğini gözet. Bir güven düzeyi veya kapsama katsayısı yazıyorsan dayanağını belirt. Örneklem standart sapması, sistematik sapma ve tahmin hatası farklı büyüklüklerdir.
4. Simülasyon için hedef kullanım, model sürümü, girdi, çözüm, geçerlilik sınırı ve mümkünse deney karşılaştırması kaydet. Kaynak yetersizken kesin güven marjı veya üretim onayı çıkarma. Ciddi karar için ilk çözümü vermeden bağımsız inceleme iste ve çelişkiyi kaynağa ve sayısal yönteme dönerek çöz.

İlkeler proje boyutuna göre uyarlanmıştır. Resmî sertifikasyon ima etmez. [NASA SE Fundamentals](https://www.nasa.gov/reference/2-0-fundamentals-of-systems-engineering/) · [NASA SE Handbook Appendix](https://www.nasa.gov/reference/system-engineering-handbook-appendix/) · [NASA-STD-7009](https://standards.nasa.gov/standard/nasa/nasa-std-7009) · [NIST TN 1297](https://www.nist.gov/pml/nist-technical-note-1297) · [OpenAI Skill evals](https://developers.openai.com/blog/eval-skills)

**Simulink:** Mevcut MATLAB/Simulink s?r?m?n? ve lisans? kontrol et; `.slx` i?in tek yazar uygula. Model parametrelerini, solver/tolerans? ve giri?leri kaydet; uygun oldu?unda yan?t? ba??ms?z SciPy veya analitik ??z?mle k?yasla. MCP/SATK ara?lar?n?n o oturumda eri?ilebilirli?ini ayr?ca do?rula.
