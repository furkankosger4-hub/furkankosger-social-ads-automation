"use client";

import { useState } from "react";

import { useMe } from "@/components/Shell";
import { Badge, Card, Empty, ErrorBox, Loading, useApi } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { ACTION_TR, dt, money, relative } from "@/lib/format";

type Approval = {
  id: string; action_type: string; status: string; risk_level: string; title: string; summary: string;
  payload: Record<string, unknown>; edited_payload: Record<string, unknown> | null; rationale: Record<string, unknown>;
  estimated_daily_spend_delta: string | null; requested_by: string; expires_at: string; decided_by: string | null;
  decided_at: string | null; decision_note: string | null; execution_result: Record<string, unknown> | null;
  dry_run: boolean; created_at: string;
};

const TABS = [
  ["pending", "Bekleyen"], ["executed", "Yürütülen"], ["execution_failed", "Hatalı"], ["rejected", "Reddedilen"],
  ["expired", "Süresi dolan"],
] as const;

// Düzenle penceresinin başlangıç içeriği (aksiyon tipine göre düzenlenebilir alanlar).
function editTemplate(a: Approval): Record<string, unknown> {
  const p = a.payload;
  switch (a.action_type) {
    case "budget_increase": return { new_budget: p.new_budget ?? "" };
    case "launch_campaign": return { ad_set_budgets: p.ad_set_budgets ?? {} };
    case "publish_organic_post": return { caption: p.caption ?? "", scheduled_at: p.scheduled_at ?? "" };
    case "send_sensitive_reply": return { reply_text: p.reply_text ?? "" };
    case "publish_creative": return { changes: {} };
    default: return {};
  }
}

const EDIT_HINT: Record<string, string> = {
  budget_increase: "new_budget: yeni günlük bütçe (hard-cap ve +%20 kuralı yeniden denetlenir)",
  launch_campaign: "ad_set_budgets: {reklam seti id: günlük bütçe}",
  publish_organic_post: "caption, scheduled_at (ISO 8601), hashtags",
  send_sensitive_reply: "reply_text: gönderilecek yanıt metni",
  publish_creative: "changes: {hook, headline, primary_text, description, cta} — yalnızca değişen alanlar; uyumluluk denetimi yeniden çalışır",
};

// Para harcatan veya yüksek riskli onaylarda ikinci tıklama istenir.
const needsConfirm = (a: Approval) =>
  ["launch_campaign", "budget_increase"].includes(a.action_type) || ["high", "critical"].includes(a.risk_level);

function ApprovalCard({ a, onDone }: { a: Approval; onDone: (msg: string) => void }) {
  const [mode, setMode] = useState<"idle" | "confirm" | "edit" | "reject">("idle");
  const [editText, setEditText] = useState(() => JSON.stringify(editTemplate(a), null, 2));
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const decide = async (decision: "approve" | "edit" | "reject") => {
    setBusy(true);
    setError(null);
    try {
      let edited: unknown;
      if (decision === "edit") {
        try {
          edited = JSON.parse(editText);
        } catch {
          throw new Error("Düzenleme geçerli bir JSON nesnesi olmalı.");
        }
      }
      const r = await api<Approval>(`/approvals/${a.id}/decision`, {
        json: { decision, note: note || null, edited_payload: edited ?? null },
      });
      onDone(`“${a.title}” → ${r.status}`);
    } catch (e) {
      setError(e instanceof ApiError || e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const pending = a.status === "pending";
  const cur = useMe()?.currency ?? "TRY";
  return (
    <article className="approval" data-testid="approval" data-action={a.action_type}>
      <header className="row-between">
        <div>
          <h3>{a.title}</h3>
          <div className="muted small">
            {ACTION_TR[a.action_type] ?? a.action_type} · {a.requested_by} · {dt(a.created_at)}
          </div>
        </div>
        <div className="badges">
          <Badge value={a.risk_level} label={`risk: ${a.risk_level}`} />
          <Badge value={a.status} />
        </div>
      </header>
      {a.estimated_daily_spend_delta && (
        <p className="spend">Günlük harcama etkisi: +{money(a.estimated_daily_spend_delta, cur)}</p>
      )}
      <pre className="pre">{a.summary}</pre>
      <details>
        <summary>Teknik ayrıntılar</summary>
        <pre className="pre small">{JSON.stringify({ payload: a.payload, edited_payload: a.edited_payload,
          rationale: a.rationale, execution_result: a.execution_result }, null, 2)}</pre>
      </details>
      {pending ? (
        <>
          <p className="muted small">Son karar: {dt(a.expires_at)} ({relative(a.expires_at)}) — sessizlik onay sayılmaz.</p>
          {mode === "edit" && (
            <label className="block">
              Düzenleme (JSON) — {EDIT_HINT[a.action_type] ?? "işleyici yeniden doğrular"}
              <textarea rows={8} value={editText} onChange={(e) => setEditText(e.target.value)} aria-label="Düzenleme" />
            </label>
          )}
          {mode === "reject" && (
            <label className="block">
              Ret notu (isteğe bağlı)
              <input value={note} onChange={(e) => setNote(e.target.value)} aria-label="Ret notu" />
            </label>
          )}
          <ErrorBox error={error} />
          <div className="actions">
            {mode === "idle" && (
              <>
                <button className="btn btn-primary" disabled={busy}
                        onClick={() => (needsConfirm(a) ? setMode("confirm") : decide("approve"))}>Onayla</button>
                <button className="btn" disabled={busy} onClick={() => setMode("edit")}>Düzenle</button>
                <button className="btn btn-danger-outline" disabled={busy} onClick={() => setMode("reject")}>Reddet</button>
              </>
            )}
            {mode === "confirm" && (
              <>
                <span className="warn-text">Bu onay {a.dry_run ? "(DRY_RUN: simüle) " : ""}harcama/yayın başlatır. Emin misiniz?</span>
                <button className="btn btn-primary" disabled={busy} onClick={() => decide("approve")}>Evet, onayla</button>
                <button className="btn" onClick={() => setMode("idle")}>Vazgeç</button>
              </>
            )}
            {mode === "edit" && (
              <>
                <button className="btn btn-primary" disabled={busy} onClick={() => decide("edit")}>Düzenle ve onayla</button>
                <button className="btn" onClick={() => setMode("idle")}>Vazgeç</button>
              </>
            )}
            {mode === "reject" && (
              <>
                <button className="btn btn-danger" disabled={busy} onClick={() => decide("reject")}>Reddi onayla</button>
                <button className="btn" onClick={() => setMode("idle")}>Vazgeç</button>
              </>
            )}
          </div>
        </>
      ) : (
        <p className="small">
          Karar: <b>{a.decided_by ?? "—"}</b> · {dt(a.decided_at)}
          {a.decision_note ? ` · not: ${a.decision_note}` : ""}
        </p>
      )}
    </article>
  );
}

export default function ApprovalsPage() {
  const [status, setStatus] = useState<string>("pending");
  const [flash, setFlash] = useState<string | null>(null);
  const { data, error, loading, reload } = useApi<Approval[]>(`/approvals?status=${status}&limit=200`, [status]);
  return (
    <>
      <h1>Onay kuyruğu</h1>
      <div className="tabs" role="tablist">
        {TABS.map(([k, label]) => (
          <button key={k} role="tab" aria-selected={status === k} className={status === k ? "tab active" : "tab"}
                  onClick={() => setStatus(k)}>{label}</button>
        ))}
      </div>
      {flash && <div className="banner banner-ok" role="status">{flash}</div>}
      <Loading show={loading && !data} />
      <ErrorBox error={error} />
      <Card>
        {data && data.length === 0 && <Empty>Bu durumda talep yok.</Empty>}
        {data?.map((a) => (
          <ApprovalCard key={a.id} a={a} onDone={(m) => { setFlash(m); void reload(); }} />
        ))}
      </Card>
    </>
  );
}
