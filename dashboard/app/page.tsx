"use client";

import Link from "next/link";

import { Badge, Card, Empty, ErrorBox, Loading, Meter, Stat, useApi } from "@/components/ui";
import { money, num } from "@/lib/format";

type Kpi = { spend: number; conversions: number; conversion_value: number; roas: number | null; cpa: number | null;
  ctr_pct: number | null };
type AdSetRow = Kpi & { name: string; ad_set_id: string };
type Overview = {
  dry_run: boolean; currency: string; report_text: string;
  report: { day: string; account: Kpi; previous_day: Kpi; targets: { roas: number; cpa: number; ctr_pct: number };
    top_ad_sets: AdSetRow[]; bottom_ad_sets: AdSetRow[]; rule_actions: Record<string, number>;
    community: { total: number; open_escalations: number } };
  today: { spent: string; projected_daily: string; daily_cap: string; spent_month: string; monthly_cap: string;
    emergency: string[] };
  counts: { pending_approvals: number; open_escalations: number; scheduled_posts: number; failed_posts_7d: number };
  missing_credentials: Record<string, string[]>;
};

function delta(cur: number | null, prev: number | null): string {
  if (cur === null || !prev) return "";
  const d = ((cur - prev) / prev) * 100;
  return `${d >= 0 ? "+" : ""}${d.toFixed(0)}% önceki güne göre`;
}

export default function OverviewPage() {
  const { data, error, loading } = useApi<Overview>("/dashboard/overview");
  if (!data) return (<><h1>Genel bakış</h1><Loading show={loading} /><ErrorBox error={error} /></>);
  const { report: r, today: t, counts: c, currency: cur } = data;
  const a = r.account;
  return (
    <>
      <h1>Genel bakış</h1>
      {t.emergency.length > 0 && (
        <div className="banner banner-danger" role="alert">Acil durum eşiği: {t.emergency.join(" · ")}</div>
      )}
      <div className="grid4">
        <Link href="/approvals" className="stat-link">
          <Stat label="Onay bekleyen" value={c.pending_approvals} tone={c.pending_approvals ? "warn" : undefined} />
        </Link>
        <Link href="/community?status=escalated" className="stat-link">
          <Stat label="Açık eskalasyon" value={c.open_escalations} tone={c.open_escalations ? "danger" : undefined} />
        </Link>
        <Link href="/calendar" className="stat-link"><Stat label="Zamanlanmış gönderi" value={c.scheduled_posts} /></Link>
        <Stat label="Başarısız gönderi (7g)" value={c.failed_posts_7d} tone={c.failed_posts_7d ? "warn" : undefined} />
      </div>

      <Card title="Harcama ve tavanlar (bugün)">
        <div className="caps">
          <div>
            <div className="row-between"><span>Planlanan günlük bütçe</span>
              <strong>{money(t.projected_daily, cur)} / {money(t.daily_cap, cur)}</strong></div>
            <Meter value={Number(t.projected_daily)} max={Number(t.daily_cap)} label="günlük tavan" />
            <div className="muted small">Bugün gerçekleşen: {money(t.spent, cur)}</div>
          </div>
          <div>
            <div className="row-between"><span>Bu ay harcanan</span>
              <strong>{money(t.spent_month, cur)} / {money(t.monthly_cap, cur)}</strong></div>
            <Meter value={Number(t.spent_month)} max={Number(t.monthly_cap)} label="aylık tavan" />
          </div>
        </div>
      </Card>

      <Card title={`Dünün performansı (${r.day})`}>
        <div className="grid4">
          <Stat label="Harcama" value={money(a.spend, cur)} hint={delta(a.spend, r.previous_day.spend)} />
          <Stat label="ROAS" value={num(a.roas)} hint={`hedef ${r.targets.roas}`}
                tone={a.roas === null ? undefined : a.roas >= r.targets.roas ? "ok" : "warn"} />
          <Stat label="CPA" value={money(a.cpa, cur)} hint={`hedef ${money(r.targets.cpa, cur)}`}
                tone={a.cpa === null ? undefined : a.cpa <= r.targets.cpa ? "ok" : "warn"} />
          <Stat label="CTR" value={a.ctr_pct === null ? "—" : `%${num(a.ctr_pct)}`} hint={`hedef %${r.targets.ctr_pct}`}
                tone={a.ctr_pct === null ? undefined : a.ctr_pct >= r.targets.ctr_pct ? "ok" : "warn"} />
        </div>
        {r.top_ad_sets.length > 0 ? (
          <table className="table">
            <thead><tr><th>En iyi reklam setleri</th><th>Harcama</th><th>ROAS</th><th>CPA</th></tr></thead>
            <tbody>
              {r.top_ad_sets.map((s) => (
                <tr key={s.ad_set_id}><td>{s.name}</td><td>{money(s.spend, cur)}</td><td>{num(s.roas)}</td>
                  <td>{money(s.cpa, cur)}</td></tr>
              ))}
            </tbody>
          </table>
        ) : <Empty>Dün için reklam seti verisi yok.</Empty>}
        {Object.keys(r.rule_actions).length > 0 && (
          <p className="small">Otomatik kural aksiyonları: {Object.entries(r.rule_actions)
            .map(([k, v]) => `${k} (${v})`).join(", ")}</p>
        )}
      </Card>

      {Object.keys(data.missing_credentials).length > 0 && (
        <Card title={<>Eksik kimlik bilgileri <Badge value="failed" label="canlı mod" /></>}>
          <ul>{Object.entries(data.missing_credentials).map(([g, v]) => <li key={g}><b>{g}</b>: {v.join(", ")}</li>)}</ul>
        </Card>
      )}

      <Card title="Günlük rapor metni (Telegram/Slack/E-posta)">
        <pre className="pre">{data.report_text}</pre>
      </Card>
    </>
  );
}
