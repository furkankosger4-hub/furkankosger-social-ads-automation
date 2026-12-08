const TZ = "Europe/Istanbul";

export function money(v: number | string | null | undefined, currency = "TRY"): string {
  if (v === null || v === undefined || v === "") return "—";
  const n = typeof v === "string" ? Number(v) : v;
  if (!Number.isFinite(n)) return "—";
  return new Intl.NumberFormat("tr-TR", { style: "currency", currency, maximumFractionDigits: 2 }).format(n);
}

export function num(v: number | string | null | undefined, digits = 2): string {
  if (v === null || v === undefined || v === "") return "—";
  const n = typeof v === "string" ? Number(v) : v;
  return Number.isFinite(n) ? new Intl.NumberFormat("tr-TR", { maximumFractionDigits: digits }).format(n) : "—";
}

export function dt(v: string | null | undefined): string {
  if (!v) return "—";
  return new Intl.DateTimeFormat("tr-TR", { dateStyle: "short", timeStyle: "short", timeZone: TZ }).format(new Date(v));
}

export function relative(v: string | null | undefined): string {
  if (!v) return "";
  const diff = new Date(v).getTime() - Date.now();
  const rtf = new Intl.RelativeTimeFormat("tr", { numeric: "auto" });
  const mins = Math.round(diff / 60000);
  if (Math.abs(mins) < 60) return rtf.format(mins, "minute");
  const hours = Math.round(mins / 60);
  if (Math.abs(hours) < 48) return rtf.format(hours, "hour");
  return rtf.format(Math.round(hours / 24), "day");
}

export const STATUS_TR: Record<string, string> = {
  pending: "Bekliyor", approved: "Onaylandı", edited: "Düzenlendi", rejected: "Reddedildi", expired: "Süresi doldu",
  executed: "Yürütüldü", execution_failed: "Yürütme hatası", active: "Aktif", paused: "Duraklatıldı",
  draft: "Taslak", archived: "Arşiv", deleted: "Silindi", error: "Hata", pending_approval: "Onay bekliyor",
  scheduled: "Zamanlandı", publishing: "Yayınlanıyor", published: "Yayınlandı", failed: "Başarısız",
  cancelled: "İptal", new: "Yeni", auto_replied: "Otomatik yanıtlandı", escalated: "Eskale", hidden: "Gizlendi",
  resolved: "Çözüldü", ignored: "Yok sayıldı",
};

export const ACTION_TR: Record<string, string> = {
  publish_creative: "Kreatif onayı", launch_campaign: "Kampanya yayına alma", budget_increase: "Bütçe artışı",
  pause_entity: "Duraklatma", publish_organic_post: "Organik gönderi", send_sensitive_reply: "Yanıt onayı",
};
