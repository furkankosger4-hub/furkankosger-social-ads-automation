"use client";

import { useState } from "react";

import { useMe } from "@/components/Shell";
import { Badge, Card, Empty, ErrorBox, Loading, useApi } from "@/components/ui";
import { api } from "@/lib/api";
import { dt, money, num } from "@/lib/format";

type Kpis = { spend: number; impressions: number; clicks: number; conversions: number; conversion_value: number;
  ctr_pct: number | null; cpa: number | null; roas: number | null };
type AdSetRow = { id: string; name: string; status: string; daily_budget: string; last_budget_change_at: string | null;
  kpis: Kpis; ads: { id: string; name: string; status: string }[] };
type CampaignRow = { id: string; name: string; platform: string; status: string; objective: string; created_at: string;
  ad_sets: AdSetRow[] };

function PauseButton({ id, level, name, onDone }: { id: string; level: "campaign" | "ad_set"; name: string;
  onDone: (msg: string) => void }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await api<{ outcome: string; reason: string }>(`/entities/${id}/pause`, { json: { level, reason } });
      setOpen(false);
      onDone(`${name}: ${r.outcome}${r.reason ? ` (${r.reason})` : ""}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  if (!open) return <button className="btn btn-small btn-danger-outline" onClick={() => setOpen(true)}>Duraklat</button>;
  return (
    <div className="inline-form">
      <input placeholder="Gerekçe (en az 3 karakter)" value={reason} onChange={(e) => setReason(e.target.value)}
             aria-label={`${name} duraklatma gerekçesi`} />
      <button className="btn btn-small btn-danger" disabled={busy || reason.trim().length < 3} onClick={submit}>
        Duraklat</button>
      <button className="btn btn-small" onClick={() => setOpen(false)}>Vazgeç</button>
      <ErrorBox error={error} />
    </div>
  );
}

export default function CampaignsPage() {
  const [days, setDays] = useState(7);
  const [flash, setFlash] = useState<string | null>(null);
  const cur = useMe()?.currency ?? "TRY";
  const { data, error, loading, reload } = useApi<CampaignRow[]>(`/dashboard/campaigns?days=${days}`);
  const done = (m: string) => { setFlash(m); void reload(); };
  return (
    <>
      <div className="row-between">
        <h1>Kampanyalar</h1>
        <label className="small">Dönem{" "}
          <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
            {[1, 7, 14, 30].map((d) => <option key={d} value={d}>Son {d} gün</option>)}
          </select>
        </label>
      </div>
      <p className="muted small">Duraklatma onay gerektirmez (zarar kesme her zaman serbest). Bütçe artışı ve yayına
        alma yalnızca onay kuyruğundan yapılır.</p>
      {flash && <div className="banner banner-ok" role="status">{flash}</div>}
      <Loading show={loading && !data} />
      <ErrorBox error={error} />
      {data && data.length === 0 && <Card><Empty>Henüz kampanya yok.</Empty></Card>}
      {data?.map((c) => (
        <Card key={c.id} title={<>{c.name} <Badge value={c.status} /></>}
              actions={c.status === "active" ? <PauseButton id={c.id} level="campaign" name={c.name} onDone={done} />
                : null}>
          <div className="muted small">{c.platform} · {c.objective} · oluşturma {dt(c.created_at)}</div>
          <div className="table-wrap">
            <table className="table" data-testid="adsets">
              <thead><tr><th>Reklam seti</th><th>Durum</th><th>Günlük bütçe</th><th>Harcama</th><th>Gösterim</th>
                <th>CTR %</th><th>CPA</th><th>ROAS</th><th>Reklamlar</th><th /></tr></thead>
              <tbody>
                {c.ad_sets.map((s) => (
                  <tr key={s.id}>
                    <td>{s.name}<div className="muted small">son bütçe değişimi: {dt(s.last_budget_change_at)}</div></td>
                    <td><Badge value={s.status} /></td>
                    <td>{money(s.daily_budget, cur)}</td>
                    <td>{money(s.kpis.spend, cur)}</td>
                    <td>{num(s.kpis.impressions, 0)}</td>
                    <td>{num(s.kpis.ctr_pct)}</td>
                    <td>{money(s.kpis.cpa, cur)}</td>
                    <td>{num(s.kpis.roas)}</td>
                    <td className="small">{s.ads.map((a) => (
                      <div key={a.id}>{a.name} <Badge value={a.status} /></div>))}</td>
                    <td>{s.status === "active" &&
                      <PauseButton id={s.id} level="ad_set" name={s.name} onDone={done} />}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      ))}
    </>
  );
}
