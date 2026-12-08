"use client";

import { useState } from "react";

import { Badge, Card, Empty, ErrorBox, Loading, useApi } from "@/components/ui";
import { qs } from "@/lib/api";
import { dt } from "@/lib/format";

type Entry = { id: string; platform: string; format: string; caption: string; hashtags: string[] | null;
  scheduled_at: string; schedule_reason: string | null; status: string; published_at: string | null;
  permalink: string | null; attempts: number; last_error: string | null; approval_id: string | null };

const STATUSES = ["", "pending_approval", "scheduled", "publishing", "published", "failed", "cancelled"];

export default function CalendarPage() {
  const [status, setStatus] = useState("");
  const { data, error, loading } = useApi<Entry[]>(`/dashboard/calendar${qs({ status })}`);
  return (
    <>
      <div className="row-between">
        <h1>İçerik takvimi</h1>
        <label className="small">Durum{" "}
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            {STATUSES.map((s) => <option key={s} value={s}>{s || "Tümü"}</option>)}
          </select>
        </label>
      </div>
      <p className="muted small">Organik gönderiler onaylandıktan sonra zamanlanır; yayıncı her dakika vadesi gelenleri
        resmi API ile yayınlar (DRY_RUN'da simüle).</p>
      <Loading show={loading && !data} />
      <ErrorBox error={error} />
      <Card>
        {data && data.length === 0 && <Empty>Kayıt yok.</Empty>}
        {data && data.length > 0 && (
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>Zaman</th><th>Platform</th><th>Metin</th><th>Durum</th><th>Yayın</th></tr></thead>
              <tbody>
                {data.map((e) => (
                  <tr key={e.id}>
                    <td>{dt(e.scheduled_at)}<div className="muted small">{e.schedule_reason}</div></td>
                    <td>{e.platform}<div className="muted small">{e.format}</div></td>
                    <td className="clip">{e.caption}
                      {e.hashtags?.length ? <div className="muted small">{e.hashtags.map((h) => (h.startsWith("#") ? h : `#${h}`)).join(" ")}</div> : null}
                    </td>
                    <td><Badge value={e.status} />
                      {e.last_error && <div className="error-text small">{e.last_error} (deneme {e.attempts})</div>}
                    </td>
                    <td>{e.published_at ? dt(e.published_at) : "—"}
                      {e.permalink && <div><a className="link" href={e.permalink} target="_blank"
                                              rel="noopener noreferrer">Gönderiyi aç</a></div>}</td>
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
