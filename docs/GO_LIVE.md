# Canlıya Geçiş Kılavuzu

Sistem `DRY_RUN=true` ile başlar. Bu belge, gerçek para harcayan ve gerçek paylaşım yapan moda
**adım adım ve geri dönülebilir** biçimde geçişi anlatır. Adımları sırayla izleyin. Bir adım başarısız
olursa bir öncekine dönün.

> Özet sıra: **kurulum → DRY_RUN ile en az 1 hafta → gölge mod (gerçek kimlik bilgisi, simüle yazma) →
> platformda hesap harcama limiti → preflight → küçük bütçeyle canlı → izleme**.

---

## 1. Altyapı kurulumu (Docker)

```bash
cp .env.example .env
cp config/brand.example.yaml config/brand.yaml          # marka rehberini doldurun
cp config/competitors.example.yaml config/competitors.yaml   # isteğe bağlı (M1 rakip notları)
```

`.env` içinde en az şunları ayarlayın:

| Değişken | Not |
|---|---|
| `APP_ENV=production` | Oturum çerezi `Secure` olur, bu yüzden HTTPS zorunludur (Caddy profili) |
| `SECRET_KEY` | En az 32 karakter rastgele değer: `python -c "import secrets;print(secrets.token_urlsafe(48))"` |
| `POSTGRES_PASSWORD` | compose bu değişkenden okur; varsayılan `socialads` değerini **üretimde değiştirin** |
| `DASHBOARD_ADMIN_EMAIL` / `DASHBOARD_ADMIN_PASSWORD_HASH` | Hash'i `make hash-password` (veya `cd backend && python -m app.cli hash-password`) üretir. Şifre en az 12 karakter olmalı; şifrenin kendisi hiçbir yere yazılmaz |
| `API_ADMIN_TOKEN` | İsteğe bağlı: betiklerden REST erişimi. Kararlar `api:<reviewer>` olarak kaydedilir |
| `DASHBOARD_BASE_URL` | ör. `https://panel.ornek.com`: bildirimlerdeki "Panel" bağlantısı |
| `DAILY_SPEND_HARD_CAP`, `MONTHLY_BUDGET_CAP`, `CURRENCY` | Hiçbir kural ya da onay bu tavanları aşamaz |

```bash
DOMAIN=panel.ornek.com docker compose --profile proxy up -d --build
docker compose ps        # migrate "exited (0)", diğerleri "healthy/running" olmalı
```

- **Yönlendirme.** Caddy, Let's Encrypt sertifikasını kendisi alır. `/webhooks/*` istekleri doğrudan API'ye,
  geri kalan her şey panele gider. API portu dışarı açılmaz.
- **Beat.** `beat` servisi **tek örnek** çalışmalıdır. Ölçeklemeyin, yoksa işler çift tetiklenir.
- **Giriş kısıtı.** Giriş denemesi sınırlaması (IP başına 15 dakikada 5 hatalı deneme) **süreç içindedir**.
  API'yi birden çok kopyayla çalıştırırsanız Caddy veya WAF katmanında da hız sınırı tanımlayın.

## 2. DRY_RUN ile prova (en az 1 hafta)

Kimlik bilgisi girilmeden sistem simülatörle çalışır:

- İçerik üretimi, onay akışı ve bildirimler gerçekten çalışır.
- Platformlara giden **yazma çağrıları simüle edilir**.

Kontrol listesi:

- [ ] Telegram veya Slack onay mesajları geliyor. Düğmeye yalnızca yetkili kullanıcılar basabiliyor.
- [ ] 09:00 günlük raporu ve haftalık rapor geliyor.
- [ ] Panel: onay, düzenleme ve ret çalışıyor; denetim kaydında `dashboard:<e-posta>` görünüyor.
- [ ] Marka rehberi (yasaklı kelimeler, ton) üretilen metinlerde doğru uygulanıyor.

**Demo veri.** Boş bir veritabanına örnek veri yazmak için `docker compose run --rm api python -m app.cli seed-demo`
çalıştırın. Yalnızca DRY_RUN modunda ve üretim dışında çalışır.

## 3. Platformda hesap harcama limiti (ikinci kilit)

Uygulama içindeki hard-cap birinci kilittir. Bir hata veya yanlış yapılandırmaya karşı **platform tarafında
da** limit tanımlayın:

- **Meta.** Business Manager → Faturalandırma → *Hesap harcama limiti* (`spend_cap`). Önerilen değer:
  `MONTHLY_BUDGET_CAP` × 1,1. Kampanya düzeyinde de limit konabilir.
- **TikTok.** Ads Manager → Hesap → *Bütçe* altında hesap düzeyinde günlük veya toplam bütçe tanımlayın.
- `preflight`, hesap harcama limiti tanımlı değilse **WARN** verir (`<platform> hesap harcama limiti`).

## 4. Gölge mod (gerçek kimlik bilgisi + `DRY_RUN=true`)

Kimlik bilgilerini girin ([API_ACCESS.md](API_ACCESS.md)) ama `DRY_RUN=true` bırakın. Bu modda:

- **Okumalar gerçektir:** hesap bilgisi, insights, organik gönderi istatistikleri.
- **Yazmalar simüle edilir:** kampanya oluşturma, bütçe, yayın ve yanıtlar `dryrun_*` kimliği alır.

Bu aşamada şunları doğrulayın:

- [ ] Metrik senkronu gerçek harcamayı doğru para biriminde çekiyor. Rakamları platform paneliyle karşılaştırın.
- [ ] Kural motorunun önerileri mantıklı. Optimizer çıktısı `audit_logs` içinde `rule.*` aksiyonları olarak görünür.
- [ ] Webhook'lar kayıtlı ve imzalar doğrulanıyor:
  - Meta: `https://<alan-adı>/webhooks/meta`
  - Telegram: `setWebhook` ile `secret_token`
  - Slack: Interactivity URL
- [ ] ⚠️ İşaretli platform alanları gerçek yanıtlarla uyuşuyor (bkz. API_ACCESS.md'deki "doğrulanmadı" notları).
  Uyuşmazlık varsa canlıya geçmeyin.

## 5. Preflight

```bash
make preflight        # = docker compose run --rm --no-deps api python -m app.cli preflight
```

Preflight şunları kontrol eder:

- sırlar;
- onay kanalı;
- webhook gizli anahtarları;
- medya depolama URL'si;
- bütçe tavanları;
- marka rehberi;
- şema sürümü ve audit trigger'ı;
- Redis;
- platform hesabı (para birimi eşleşmesi ve harcama limiti).

**Herhangi bir FAIL varsa çıkış kodu 1 olur. Canlıya geçmeyin.** Canlı modda WARN satırlarını da tek tek
değerlendirin.

## 6. Canlı moda geçiş

`.env` dosyasında şunları ayarlayın:

```dotenv
DRY_RUN=false
LIVE_MODE_CONFIRMATION=I_UNDERSTAND_REAL_MONEY_WILL_BE_SPENT
# İlk hafta için düşük tavan önerilir:
DAILY_SPEND_HARD_CAP=500
```

```bash
docker compose up -d          # api, worker ve beat yeni ortamla yeniden başlar
make preflight
```

- **Onay cümlesi.** Cümle eksik veya hatalıysa uygulama **başlamaz**. Bu bilinçli bir tasarım.
- **Mod bandı.** Panelin üst bandı kırmızı **CANLI MOD** olur.
- **İlk kampanya.** Kampanyalar her zaman **PAUSED** oluşturulur. İlk canlı kampanyayı küçük bir bütçeyle kurun,
  "yayına al" onayını panelden verin ve platform panelinde durumunu doğrulayın.
- **Bütçe artışları.** Otomatik artış günde en fazla %20'dir. Daha fazlası her zaman onaya düşer.

## 7. İzleme

| Ne | Nerede |
|---|---|
| Harcama ve tavanlar | Panel → Genel bakış / Güvenlik |
| Bekleyen onaylar ve süreleri | Panel → Onaylar; Telegram/Slack hatırlatmaları |
| Hatalı yürütmeler | Panel → Onaylar → *Hatalı*; `audit_logs.outcome='failure'` |
| Eskalasyonlar | Panel → Topluluk → *Eskale* |
| Servis sağlığı | `docker compose ps` (healthcheck), `make logs` |
| Kritik uyarılar | Telegram/Slack/E-posta: zamanlanmış iş hatası, metrik senkronu hatası, yayın hatası, eskalasyon, acil durdurma |

## 8. Acil durum ve geri alma

1. **Kill-switch.** Panel → Güvenlik → gerekçe yazın, `DURDUR` yazın, **Tüm kampanyaları durdur**.
   Onay beklemeden bütün aktif kampanyalar duraklatılır ve kritik uyarı gider. Aynı işlem
   `POST /dashboard/emergency-stop` ile de yapılabilir.
2. **Tek varlık.** Panel → Kampanyalar → **Duraklat** (kampanya veya reklam seti).
3. **Simülasyona dönüş.** `.env` içinde `DRY_RUN=true` yapın ve `docker compose up -d` çalıştırın. Bundan sonra
   platformlara hiçbir yazma gitmez. Mevcut kampanyalar platformda kendi durumlarında kalır, bu yüzden önce
   1. adımı uygulayın.
4. **Son çare.** Meta/TikTok panelinden hesabı veya kampanyaları elle durdurun. Sistemin üretmiş olduğu
   jetonları iptal edin (Meta Business Manager → Sistem kullanıcıları).

**Sürüm geri alma.** İmajlar `IMAGE_TAG` ile etiketlenir:

```bash
IMAGE_TAG=<önceki> docker compose up -d --no-build
```

Migration geri alma (`alembic downgrade -1`) veri kaybettirebilir: önce yedek alın (§9).

## 9. Yedekleme

```bash
docker compose exec -T postgres pg_dump -U socialads -Fc socialads > yedek_$(date +%F).dump
# geri yükleme: docker compose exec -T postgres pg_restore -U socialads -d socialads --clean < yedek.dump
```

- **Ne zaman.** Günlük alın ve 30 gün saklayın.
- **Denetim kaydı.** `audit_logs` yalnızca ekleme kabul eder; yedekler denetim izinin de yedeğidir.
- **KVKK.** Topluluk mesajları `COMMUNITY_RETENTION_DAYS` (varsayılan 180) gün sonunda anonimleştirilir.
  Yedek saklama süresini buna göre belirleyin.

## 10. Bilinen sınırlar

- **Canlı yayın kapsamı.** Canlı organik yayın ve yanıt yalnızca Instagram ve Facebook için uygulanmıştır.
  TikTok, LinkedIn ve X için içerik üretilir ama canlı yayın istemcisi yoktur (simüle edilir).
- **Simülatör durumu süreç içinde tutulur.** DRY_RUN modunda, kimlik bilgisi yokken API ve worker ayrı
  simülatör örnekleri tutar. Duraklatma, acil durdurma ve rotasyon her süreçte çalışır, ama Docker yığınında
  simüle **metrik üretimi** yapılmaz. Simüle metrik için `simulate` / `seed-demo` CLI komutlarını kullanın.
  Gölge ve canlı modda metrikler platformdan gelir.
- **Doğrulanmamış alanlar.** ⚠️ işaretli platform alanları belgeler üzerinden yazıldı, gerçek hesapla
  doğrulanmadı. Bunlar 4. adımda doğrulanmalı.
