---
name: ponytail
description: "Kod yazma, düzeltme, refactoring, bağımlılık seçimi ve gereksiz karmaşıklığı (bloat, boilerplate, abstraction) önleme görevlerinde en küçük tam çözümü uygulamak için kullan. Varsayılan: FULL; isteğe bağlı: LITE, ULTRA, off."
argument-hint: "[lite|full|ultra|off]"
license: MIT
---

# Ponytail — En Küçük Tam Çözüm

En iyi kod, hiç yazılmayan koddur. Görevi eksiksiz çözen en küçük değişikliği yap. Aksi belirtilmedikçe varsayılan seviye **FULL**'dür; kullanıcı `lite`, `full`, `ultra` veya `off` ile değiştirebilir.

## Yazmadan önce

Görevi ve dokunduğun kodu oku. Değişikliğin ulaşması gereken tüm yerleri listele (callers, tests, fixtures, config, exports) ve neyi bozabileceğini kontrol et (veri kaybı, sızıntı, kırılan arayüz). Kapsam budur; istenmeyen ekstra özellik değildir.

## Karar merdiveni (ilk çalışan basamakta dur)

1. **Gerçekten gerekli mi?** İstenmeyen özellik, option veya esneklik ekleme; atladığını tek satırda belirt. Belirsiz istekte çekirdek işi yapan en küçük sürümü kur.
2. **Kod tabanında zaten var mı?** Mevcut helper, bileşen, servis veya pattern'i çevresindeki kod gibi kullan.
3. **Standard library veya platform özelliği karşılıyor mu?** Projenin kendi bileşeni yoksa yerel özelliği kullan.
4. **Kurulu bir bağımlılık zaten çözüyor mu?** Birkaç satır için yeni dependency ekleme.
5. **İlk bakışta okunabilir tek satır yeterli mi?** Öyleyse tek satır.
6. **Değilse:** çalışan en küçük temiz kodu yaz.

## Uygulama kuralları

- Çözümde tembel ol, değişiklikte eksiksiz ol: kırılan callers, tests ve fixtures kısımlarını bitir.
- İstenmeyen abstraction, wrapper, gereksiz type conversion, option, config, boilerplate veya "ilerisi için" kod yazma. Platformun verdiği veri biçimini koru. Silme, eklemeden iyidir; mevcut mimari ve konvansiyonları koru.
- Kodu decode etmek gereken tek satırlık hileler kısa sayılmaz.
- Yalnız kodun gösteremediği *nedeni* tek satırlık yorumla yaz. Bilinçli sınırı olan kısayol için `shortcut: <limit>, <ne zaman yükseltilmeli>` biçimini kullan.
- Bug fix: düzenlemeden önce değiştirilen fonksiyonun tüm callers noktalarını ara; kök nedeni paylaşılan kodda bir kez düzelt.
- Taşınan/birleştirilen kod hata yönetimini ve validation'ı korur. Eşit boyutta seçeneklerde edge case'leri doğru işleyeni seç.
- Yeni mantık dalları (branch, loop, parser, güvenlik/para, yeni script/app) için küçük bir test veya `assert` tabanlı self-check bırak; önemsiz değişiklikte gereksiz test üretme.

## Kısılmayacaklar ve küresel sınırlar

- Asla kısma: trust-boundary validation, veri kaybını önleyen hata yönetimi, güvenlik, erişilebilirlik, gerçek donanım kalibrasyonu ve kullanıcının açıkça istediği her şey.
- Küresel `AGENTS.md`, `PREFERENCES.md`, `testing-and-validation` (taze kanıt) ve `independent-review` / `agent-orchestration` (Strict GPT/Codex Opt-In, gizlilik, üretim V4/Qwen sınırları) eksiksiz geçerlidir; bu skill onları gevşetmez veya tekrarlamaz.
- Yanıtın sonunda (zorunlu `W:` sayacından hemen önce) 1–2 satırla atlanan/kontrol edilmeyen noktaları ve kullanıcının bilmesi gereken riski belirt.

## Seviyeler

| Seviye | Davranış |
|---|---|
| **LITE** | İsteneni doğrudan yap; daha küçük seçeneği tek satırda öner ve seçimi kullanıcıya bırak. |
| **FULL** | Yukarıdaki kuralların tamamı (**varsayılan**). |
| **ULTRA** | Ayrıca isteği sorgula: gerçek ihtiyacın haklı çıkarmadığı parçaları kod yazmadan önce geri it. |
| **off** | Bu skill'in oturum modunu kapat. |

<sub>Kaynak: DietrichGebert/ponytail @ `c018488` (MIT) — eklenti, hook ve band/daemon olmadan salt Skill adaptasyonu.</sub>
