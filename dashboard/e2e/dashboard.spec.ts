import { expect, test, type Page } from "@playwright/test";

const EMAIL = "admin@e2e.test";
const PASSWORD = "e2e-test-password-123";
const API_TOKEN = "e2e-api-token-0123456789abcdef";

test.describe.configure({ mode: "serial" });

async function login(page: Page) {
  await page.goto("/login");
  await page.getByLabel("E-posta").fill(EMAIL);
  await page.getByLabel("Şifre").fill(PASSWORD);
  await page.getByRole("button", { name: "Giriş yap" }).click();
  await expect(page.getByTestId("mode-banner")).toBeVisible();
}

test("oturumsuz erişim giriş sayfasına yönlendirir; hatalı şifre reddedilir", async ({ page }) => {
  await page.goto("/approvals");
  await expect(page).toHaveURL(/\/login\?next=%2Fapprovals/);
  await page.getByLabel("E-posta").fill(EMAIL);
  await page.getByLabel("Şifre").fill("yanlis-sifre-123456");
  await page.getByRole("button", { name: "Giriş yap" }).click();
  await expect(page.locator(".error")).toContainText("hatalı");
});

test("giriş: güvenli çerez, DRY_RUN bandı ve genel bakış", async ({ page, context }) => {
  await login(page);
  await expect(page.getByTestId("mode-banner")).toContainText("DRY_RUN");
  const cookie = (await context.cookies()).find((c) => c.name === "sa_session");
  expect(cookie?.httpOnly).toBe(true);
  expect(cookie?.sameSite).toBe("Strict");
  await expect(page.getByRole("link", { name: /Onay bekleyen/ })).toContainText("4");
  await expect(page.getByText("Harcama ve tavanlar (bugün)")).toBeVisible();
});

test("CSRF başlığı olmadan çerezli POST reddedilir; Bearer token ile okuma çalışır", async ({ page }) => {
  await login(page);
  const pending = await page.request.get("/api/approvals?status=pending");
  expect(pending.ok()).toBeTruthy();
  const [first] = (await pending.json()) as { id: string }[];
  const res = await page.request.post(`/api/approvals/${first.id}/decision`, { data: { decision: "reject" } });
  expect(res.status()).toBe(403);
  const anon = await page.request.get("/api/dashboard/overview", { headers: { Cookie: "" } });
  expect(anon.status()).toBe(401);
  const viaToken = await page.request.get("/api/hard-cap", {
    headers: { Authorization: `Bearer ${API_TOKEN}`, Cookie: "" },
  });
  expect(viaToken.ok()).toBeTruthy();
});

test("onay kuyruğu: onayla (rotasyon), düzenle-onayla, reddet", async ({ page }) => {
  await login(page);
  await page.getByRole("link", { name: "Onaylar" }).click();
  const cards = page.getByTestId("approval");
  await expect(cards).toHaveCount(4);

  // 1) Yorgunluk varyasyonu (orta risk): doğrudan onay → reklam setine rotasyon (DRY_RUN simülatör)
  const variant = cards.filter({ hasText: "YORGUNLUK" }).first();
  await variant.getByRole("button", { name: "Onayla" }).click();
  await expect(page.getByRole("status")).toContainText("executed");
  await expect(cards).toHaveCount(3);

  // 2) Destek DM yanıtı (yüksek risk): düzenle → JSON → onay
  const support = cards.filter({ hasText: "support_request" });
  await support.getByRole("button", { name: "Düzenle" }).click();
  await support.getByLabel("Düzenleme").fill(JSON.stringify({ reply_text: "Merhaba, siparişinizi DM'den kontrol ediyoruz." }));
  await support.getByRole("button", { name: "Düzenle ve onayla" }).click();
  await expect(page.getByRole("status")).toContainText("executed");
  await expect(cards).toHaveCount(2);

  // 3) Şikâyet yanıtı: ret notu ile reddet
  const complaint = cards.filter({ hasText: "complaint" });
  await complaint.getByRole("button", { name: "Reddet" }).click();
  await complaint.getByLabel("Ret notu").fill("Müşteri hizmetleri telefonla dönecek");
  await complaint.getByRole("button", { name: "Reddi onayla" }).click();
  await expect(page.getByRole("status")).toContainText("rejected");
  await expect(cards).toHaveCount(1);

  // Geçmiş sekmeleri: kararı veren panel kullanıcısıdır
  await page.getByRole("tab", { name: "Reddedilen" }).click();
  await expect(cards.filter({ hasText: "complaint" })).toContainText(`dashboard:${EMAIL}`);
  await page.getByRole("tab", { name: "Yürütülen" }).click();
  await expect(cards.filter({ hasText: "support_request" })).toContainText(`dashboard:${EMAIL}`);
  // Onaylanan varyasyon reklam setlerine eklendi (yürütme sonucu kartın teknik ayrıntılarında)
  await expect(cards.filter({ hasText: "YORGUNLUK" }).filter({ hasText: `dashboard:${EMAIL}` }))
    .toContainText('"rotated"');
});

test("geçersiz düzenlemeler reddedilir (istemci JSON + sunucu uyumluluk) ve talep beklemede kalır", async ({ page }) => {
  await login(page);
  await page.goto("/approvals");
  const card = page.getByTestId("approval").first();
  await expect(card).toHaveAttribute("data-action", "publish_creative");
  await card.getByRole("button", { name: "Düzenle" }).click();
  await card.getByLabel("Düzenleme").fill("{bozuk json");
  await card.getByRole("button", { name: "Düzenle ve onayla" }).click();
  await expect(card.getByRole("alert")).toContainText("JSON");
  // Marka rehberindeki yasaklı kelime ("mucize") → sunucu 422, ihlal listesi gösterilir
  await card.getByLabel("Düzenleme").fill(JSON.stringify({ changes: { headline: "Mucize kahve burada" } }));
  await card.getByRole("button", { name: "Düzenle ve onayla" }).click();
  await expect(card.getByRole("alert")).toContainText(/mucize/i);
  await page.reload();
  await expect(page.getByTestId("approval")).toHaveCount(1);
});

test("denetim kaydı panel kararlarını gösterir", async ({ page }) => {
  await login(page);
  await page.goto("/audit");
  await page.getByLabel("Aksiyon").fill("approval.");
  await page.getByRole("button", { name: "Filtrele" }).click();
  const table = page.getByTestId("audit");
  await expect(table).toContainText(`dashboard:${EMAIL}`);
  await expect(table).toContainText("approval.");
});

test("acil durdurma: DURDUR yazılmadan çalışmaz, sonra tüm kampanyaları duraklatır", async ({ page }) => {
  await login(page);
  await page.goto("/campaigns");
  await expect(page.getByText("Kış Abonelik Testi")).toBeVisible();
  await page.goto("/safety");
  const stop = page.getByRole("button", { name: "Tüm kampanyaları durdur" });
  await expect(stop).toBeDisabled();
  await page.getByLabel("Gerekçe").fill("E2E acil durdurma testi");
  await page.getByLabel("Onay metni").fill("durdur");
  await expect(stop).toBeDisabled();
  await page.getByLabel("Onay metni").fill("DURDUR");
  await stop.click();
  await expect(page.getByRole("status")).toContainText("1 kampanya duraklatıldı");
  await page.goto("/campaigns");
  await expect(page.locator(".card").filter({ hasText: "Kış Abonelik Testi" }).locator("[data-status]").first())
    .toHaveAttribute("data-status", "paused");
});

test("topluluk, takvim ve çıkış", async ({ page }) => {
  await login(page);
  await page.goto("/community?status=escalated");
  await expect(page.locator("tbody tr")).not.toHaveCount(0);
  for (const row of await page.locator("tbody tr").all()) await expect(row).toHaveAttribute("data-status", "escalated");
  await page.goto("/calendar");
  await expect(page.locator("tbody tr").first()).toBeVisible();
  await page.getByRole("button", { name: "Çıkış" }).click();
  await expect(page).toHaveURL(/\/login/);
  await page.goto("/");
  await expect(page).toHaveURL(/\/login/);
});
