"use client";

import { useState } from "react";

import { useMe } from "@/components/Shell";
import { Badge, Card, ErrorBox, Loading, Meter, useApi } from "@/components/ui";
import { api } from "@/lib/api";
import { dt, money } from "@/lib/format";

type HardCap = { currency: string; dry_run: boolean; daily_cap: string; monthly_cap: string; projected_daily: string;
  spent_today: string; spent_month: string; emergency: string[] };
type Rule = { id: string; name: string; description: string | null; type: string; level: string; frequency: string;
  priority: number; cooldown_hours: number; requires_approval: boolean; is_active: boolean;
  conditions: Record<string, unknown>; action: Record<string, unknown>; last_evaluated_at: string | null;
  last_triggered_at: string | null };

function EmergencyStop({ onDone }: { onDone: () => void }) {
  const [confirm, setConfirm] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ready = confirm === "DURDUR" && reason.trim().length >= 5;
  const fire = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await api<{ paused: number }>("/dashboard/emergency-stop", { json: { confirm, reason } });
      setResult(`Acil durdurma uygulandı: ${r.paused} kampanya duraklatıldı.`);
      setConfirm("");
      setReason("");
      onDone();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card title="Acil durdurma (kill-switch)">
      <p>Tüm <b>aktif</b> kampanyaları anında duraklatır ve kritik uyarı gönderir. Onay gerektirmez; yeniden başlatma
        yalnızca onay kuyruğundan yapılabilir.</p>
      <div className="form-grid">
        <label>Gerekçe (en az 5 karakter)
          <input value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Gerekçe" /></label>
        <label>Onaylamak için <code>DURDUR</code> yazın
          <input value={confirm} onChange={(e) => setConfirm(e.target.value)} aria-label="Onay metni"
                 autoComplete="off" /></label>
      </div>
      <ErrorBox error={error} />
      {result && <div className="banner banner-ok" role="status">{result}</div>}
      <button className="btn btn-danger" disabled={!ready || busy} onClick={fire}>Tüm kampanyaları durdur</button>
    </Card>
  );
}

export default function SafetyPage() {
  const cur = useMe()?.currency ?? "TRY";
  const cap = useApi<HardCap>("/hard-cap");
  const rules = useApi<Rule[]>("/rules");
  const h = cap.data;
  return (
    <>
      <h1>Güvenlik</h1>
      <ErrorBox error={cap.error ?? rules.error} />
      <Loading show={cap.loading && !h} />
      {h && (
        <Card title="Harcama tavanı (hard-cap)">
          <p className="muted small">Hiçbir algoritma veya onay bu tavanları aşan bir API çağrısı yapamaz. Değerler yalnızca
            ortam değişkenlerinden (DAILY_SPEND_HARD_CAP, MONTHLY_BUDGET_CAP) okunur; panelden değiştirilemez.</p>
          <div className="caps">
            <div>
              <div className="row-between"><span>Günlük (öngörülen / tavan)</span>
                <strong>{money(h.projected_daily, cur)} / {money(h.daily_cap, cur)}</strong></div>
              <Meter value={Number(h.projected_daily)} max={Number(h.daily_cap)} label="Günlük tavan" />
              <div className="muted small">Bugün gerçekleşen: {money(h.spent_today, cur)}</div>
            </div>
            <div>
              <div className="row-between"><span>Aylık (gerçekleşen / tavan)</span>
                <strong>{money(h.spent_month, cur)} / {money(h.monthly_cap, cur)}</strong></div>
              <Meter value={Number(h.spent_month)} max={Number(h.monthly_cap)} label="Aylık tavan" />
            </div>
          </div>
          {h.emergency.length > 0 && (
            <div className="banner banner-danger" role="alert">Acil durum koşulu: {h.emergency.join(" · ")}</div>)}
        </Card>
      )}
      <EmergencyStop onDone={() => void cap.reload()} />
      <Card title="Optimizasyon kuralları">
        {rules.data && (
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>Öncelik</th><th>Kural</th><th>Tür</th><th>Sıklık</th><th>Onay</th><th>Durum</th>
                <th>Son tetiklenme</th></tr></thead>
              <tbody>
                {rules.data.map((r) => (
                  <tr key={r.id}>
                    <td>{r.priority}</td>
                    <td>{r.name}<div className="muted small">{r.description}</div>
                      <details><summary className="small">Koşul / aksiyon</summary>
                        <pre className="pre small">{JSON.stringify({ conditions: r.conditions, action: r.action }, null, 2)}</pre>
                      </details></td>
                    <td>{r.type}<div className="muted small">{r.level}</div></td>
                    <td>{r.frequency}<div className="muted small">bekleme {r.cooldown_hours} sa</div></td>
                    <td>{r.requires_approval ? "Gerekli" : "Otomatik"}</td>
                    <td><Badge value={r.is_active ? "active" : "paused"} /></td>
                    <td>{dt(r.last_triggered_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </>
  );
}
