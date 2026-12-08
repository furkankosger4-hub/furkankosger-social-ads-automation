"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense } from "react";

import { Badge, Card, Empty, ErrorBox, Loading, useApi } from "@/components/ui";
import { qs } from "@/lib/api";
import { dt, num } from "@/lib/format";

type Interaction = { id: string; platform: string; channel: string; author: string | null; text: string;
  received_at: string; intent: string; confidence: string | null; sensitive: boolean; status: string;
  reply_text: string | null; replied_at: string | null; approval_id: string | null; escalated_to: string | null;
  summary: string | null };

const FILTERS = [["", "Tümü"], ["escalated", "Eskale"], ["pending_approval", "Onay bekleyen"],
  ["auto_replied", "Otomatik yanıt"], ["hidden", "Gizlenen"], ["ignored", "Yok sayılan"]] as const;

function CommunityInner() {
  const status = useSearchParams().get("status") ?? "";
  const { data, error, loading } = useApi<Interaction[]>(`/dashboard/interactions${qs({ status, limit: 200 })}`);
  return (
    <>
      <h1>Topluluk</h1>
      <div className="tabs">
        {FILTERS.map(([k, label]) => (
          <Link key={k} className={status === k ? "tab active" : "tab"}
                href={k ? `/community?status=${k}` : "/community"}>{label}</Link>
        ))}
      </div>
      <p className="muted small">Şikâyet/kriz içerikleri insana devredilir (Slack/Telegram/WhatsApp); hassas yanıtlar onay
        kuyruğuna düşer. Mesaj metinleri saklama süresi sonunda anonimleştirilir (KVKK).</p>
      <Loading show={loading && !data} />
      <ErrorBox error={error} />
      <Card>
        {data && data.length === 0 && <Empty>Kayıt yok.</Empty>}
        {data && data.length > 0 && (
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>Zaman</th><th>Kanal</th><th>Mesaj</th><th>Niyet</th><th>Durum</th><th>Yanıt</th></tr></thead>
              <tbody>
                {data.map((i) => (
                  <tr key={i.id} data-status={i.status}>
                    <td>{dt(i.received_at)}</td>
                    <td>{i.platform}<div className="muted small">{i.channel} · {i.author ?? "—"}</div></td>
                    <td className="clip">{i.text}{i.summary && <div className="muted small">{i.summary}</div>}</td>
                    <td>{i.intent}<div className="muted small">güven {num(i.confidence)}{i.sensitive ? " · hassas" : ""}</div></td>
                    <td><Badge value={i.status} />
                      {i.escalated_to ? <div className="muted small">→ {i.escalated_to}</div> : null}</td>
                    <td className="clip small">{i.reply_text ?? "—"}
                      {i.approval_id && <div><Link className="link" href="/approvals">Onay kuyruğu</Link></div>}</td>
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

export default function CommunityPage() {
  return <Suspense fallback={<Loading show />}><CommunityInner /></Suspense>;
}
