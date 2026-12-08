"use client";

import { useEffect, useState, type FormEvent } from "react";

import { Badge, Card, Empty, ErrorBox } from "@/components/ui";
import { api, qs } from "@/lib/api";
import { dt } from "@/lib/format";

type Row = { id: number; at: string; actor_type: string; actor: string; action: string; entity_type: string | null;
  entity_id: string | null; platform: string | null; outcome: string; dry_run: boolean;
  decision: Record<string, unknown> | null; error: string | null; approval_id: string | null };
type Page = { items: Row[]; next_before_id: number | null };

export default function AuditPage() {
  const [filters, setFilters] = useState({ action: "", entity_id: "", outcome: "" });
  const [rows, setRows] = useState<Row[] | null>(null);
  const [next, setNext] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = async (before?: number) => {
    setBusy(true);
    setError(null);
    try {
      const p = await api<Page>(`/dashboard/audit${qs({ ...filters, before_id: before, limit: 50 })}`);
      setRows((prev) => (before && prev ? [...prev, ...p.items] : p.items));
      setNext(p.next_before_id);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  const submit = (e: FormEvent) => { e.preventDefault(); void load(); };
  // İlk yükleme (filtresiz)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { void load(); }, []);

  return (
    <>
      <h1>Denetim kaydı</h1>
      <p className="muted small">Her ajan kararı ve dış çağrı yapılandırılmış JSON olarak yazılır; tablo yalnızca ekleme
        kabul eder (güncelleme/silme veritabanı tetikleyicisiyle engellenir).</p>
      <form className="filters" onSubmit={submit}>
        <input placeholder="Aksiyon öneki (ör. approval., budget)" value={filters.action} aria-label="Aksiyon"
               onChange={(e) => setFilters({ ...filters, action: e.target.value })} />
        <input placeholder="Varlık ID" value={filters.entity_id} aria-label="Varlık ID"
               onChange={(e) => setFilters({ ...filters, entity_id: e.target.value })} />
        <select value={filters.outcome} aria-label="Sonuç" onChange={(e) => setFilters({ ...filters, outcome: e.target.value })}>
          <option value="">Tüm sonuçlar</option>
          {["success", "simulated", "blocked", "failure", "skipped", "queued_for_approval"].map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
        <button className="btn btn-primary" disabled={busy}>Filtrele</button>
      </form>
      <ErrorBox error={error} />
      <Card>
        {rows && rows.length === 0 && <Empty>Kayıt yok.</Empty>}
        {rows && rows.length > 0 && (
          <div className="table-wrap">
            <table className="table" data-testid="audit">
              <thead><tr><th>#</th><th>Zaman</th><th>Aktör</th><th>Aksiyon</th><th>Varlık</th><th>Sonuç</th><th>Karar</th></tr></thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.id}>
                    <td className="muted">{r.id}</td>
                    <td>{dt(r.at)}</td>
                    <td>{r.actor}<div className="muted small">{r.actor_type}</div></td>
                    <td><code>{r.action}</code>{r.dry_run && <div className="muted small">DRY_RUN</div>}</td>
                    <td className="small">{r.entity_type ?? "—"}<div className="muted mono">{r.entity_id ?? ""}</div></td>
                    <td><Badge value={r.outcome} />{r.error && <div className="error-text small">{r.error}</div>}</td>
                    <td>{r.decision && (
                      <details><summary>JSON</summary><pre className="pre small">{JSON.stringify(r.decision, null, 2)}</pre></details>)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {next && <button className="btn" disabled={busy} onClick={() => load(next)}>Daha eski kayıtlar</button>}
      </Card>
    </>
  );
}
