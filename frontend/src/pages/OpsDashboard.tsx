import { FormEvent, useCallback, useEffect, useState } from "react";
import { api, OpsMetrics, ShipmentDetail, ShipmentSummary } from "../api";

interface Props {
  onOpenCustomerChat: (awb: string) => void;
}

function fmtMedian(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${(seconds / 60).toFixed(1)}m`;
  return `${(seconds / 3600).toFixed(2)}h`;
}

export default function OpsDashboard({ onOpenCustomerChat }: Props) {
  const [metrics, setMetrics] = useState<OpsMetrics | null>(null);
  const [items, setItems] = useState<ShipmentSummary[]>([]);
  const [reasonFilter, setReasonFilter] = useState("all");
  const [statusFilter, setStatusFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [selectedAwb, setSelectedAwb] = useState<string | null>(null);
  const [detail, setDetail] = useState<ShipmentDetail | null>(null);
  const [opsText, setOpsText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const loadList = useCallback(async () => {
    try {
      const [m, list] = await Promise.all([
        api.getMetrics(),
        api.listShipments({ reason_code: reasonFilter, status: statusFilter, search }),
      ]);
      setMetrics(m);
      setItems(list.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load dashboard");
    }
  }, [reasonFilter, statusFilter, search]);

  const loadDetail = useCallback(async (awb: string) => {
    try {
      const d = await api.getShipmentDetail(awb);
      setDetail(d);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load shipment");
    }
  }, []);

  useEffect(() => {
    loadList();
  }, [loadList]);

  useEffect(() => {
    if (selectedAwb) loadDetail(selectedAwb);
  }, [selectedAwb, loadDetail]);

  const handleSync = async () => {
    setError("");
    setBusy(true);
    try {
      await api.syncNdrs(1, false);
      await loadList();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sync failed");
    } finally {
      setBusy(false);
    }
  };

  const activeConv = detail?.conversations[0];

  const handleTakeover = async (enabled: boolean) => {
    if (!activeConv || !selectedAwb) return;
    setError("");
    setBusy(true);
    try {
      await api.setTakeover(activeConv.id, enabled);
      await loadDetail(selectedAwb);
      await loadList();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Takeover update failed");
    } finally {
      setBusy(false);
    }
  };

  const handleOpsReply = async (e: FormEvent) => {
    e.preventDefault();
    if (!activeConv || !selectedAwb || !opsText.trim()) return;
    setError("");
    setBusy(true);
    try {
      await api.opsReply(activeConv.id, opsText.trim());
      setOpsText("");
      await loadDetail(selectedAwb);
      await loadList();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Reply failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      {error && <div className="error-banner">{error}</div>}

      <div className="kpi-grid">
        <div className="card">
          <div className="kpi-label">Contacted</div>
          <div className="kpi-val">{metrics?.contacted_count ?? 0}</div>
          <div className="kpi-sub">of {metrics?.total_shipments ?? 0} synced NDRs</div>
        </div>
        <div className="card">
          <div className="kpi-label">Resolved</div>
          <div className="kpi-val">{metrics?.resolved_count ?? 0}</div>
          <div className="kpi-sub">
            RTO: {metrics?.rto_count ?? 0} • Escalated: {metrics?.escalated_count ?? 0}
          </div>
        </div>
        <div className="card">
          <div className="kpi-label">Rescued %</div>
          <div className="kpi-val">{metrics ? `${metrics.rescued_percentage}%` : "0%"}</div>
          <div className="kpi-sub">Opted out: {metrics?.opted_out_count ?? 0}</div>
        </div>
        <div className="card">
          <div className="kpi-label">Median Resolution</div>
          <div className="kpi-val">{fmtMedian(metrics?.median_resolution_seconds)}</div>
          <div className="kpi-sub">Target: &lt; 2h</div>
        </div>
        <div className="card">
          <div className="kpi-label">AI Cost / Rescued</div>
          <div className="kpi-val">₹{(metrics?.cost_per_rescued_inr ?? 0).toFixed(4)}</div>
          <div className="kpi-sub">Budget cap: ₹10.00 / shipment</div>
        </div>
      </div>

      <div className="card" style={{ marginBottom: 16 }}>
        <div className="toolbar" style={{ marginBottom: 0 }}>
          <input
            placeholder="Search AWB, brand, customer..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            style={{ width: 220 }}
          />
          <select value={reasonFilter} onChange={(e) => setReasonFilter(e.target.value)}>
            <option value="all">All NDR reasons</option>
            <option value="CUSTOMER_NOT_REACHABLE">CUSTOMER_NOT_REACHABLE</option>
            <option value="ADDRESS_ISSUE">ADDRESS_ISSUE</option>
            <option value="COD_NOT_READY">COD_NOT_READY</option>
            <option value="FUTURE_DELIVERY_REQUESTED">FUTURE_DELIVERY_REQUESTED</option>
            <option value="CUSTOMER_REFUSED">CUSTOMER_REFUSED</option>
          </select>
          <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
            <option value="all">All statuses</option>
            <option value="open">Open</option>
            <option value="resolved">Resolved</option>
            <option value="escalated">Escalated</option>
            <option value="rto">RTO</option>
            <option value="opted_out">Opted Out</option>
          </select>
          <button className="btn btn-secondary" onClick={loadList} disabled={busy}>
            Refresh
          </button>
          <button className="btn" onClick={handleSync} disabled={busy}>
            Sync Open NDRs (TMS)
          </button>
        </div>
      </div>

      <div className="ops-grid">
        <div className="card" style={{ overflowX: "auto", padding: 0 }}>
          <table>
            <thead>
              <tr>
                <th>AWB</th>
                <th>Brand</th>
                <th>NDR Reason</th>
                <th>TMS Status</th>
                <th>Resolution</th>
                <th>COD</th>
              </tr>
            </thead>
            <tbody>
              {items.length === 0 ? (
                <tr>
                  <td colSpan={6} style={{ textAlign: "center", color: "var(--muted)", padding: 24 }}>
                    No shipments yet. Start a Customer Chat or click &ldquo;Sync Open NDRs (TMS)&rdquo;.
                  </td>
                </tr>
              ) : (
                items.map((s) => (
                  <tr
                    key={s.awb}
                    className={selectedAwb === s.awb ? "selected" : ""}
                    onClick={() => setSelectedAwb(s.awb)}
                  >
                    <td>
                      <strong>{s.awb}</strong>
                      <div style={{ fontSize: 11, color: "var(--muted)" }}>
                        {s.customer_phone_masked}
                      </div>
                    </td>
                    <td>{s.brand}</td>
                    <td style={{ fontSize: 12 }}>{s.reason_code}</td>
                    <td style={{ fontSize: 12 }}>{s.tms_status}</td>
                    <td>
                      <span className={`badge badge-${s.resolution_status}`}>
                        {s.resolution_status}
                      </span>
                      {Boolean(s.human_takeover) && (
                        <span className="badge badge-escalated" style={{ marginLeft: 4 }}>
                          OPS
                        </span>
                      )}
                    </td>
                    <td>₹{s.cod_amount}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        <div className="card">
          {!detail ? (
            <div style={{ color: "var(--muted)", textAlign: "center", padding: 24 }}>
              Select a shipment to view its conversation, event timeline, and takeover controls.
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                <div>
                  <h3 style={{ margin: 0 }}>{detail.shipment.awb}</h3>
                  <div style={{ fontSize: 12, color: "var(--muted)" }}>
                    {detail.shipment.brand} • {detail.shipment.address_city} ({detail.shipment.address_pincode}) • {detail.shipment.payment_mode}
                  </div>
                </div>
                <button
                  className="btn btn-secondary"
                  style={{ fontSize: 12, padding: "5px 10px" }}
                  onClick={() => onOpenCustomerChat(detail.shipment.awb)}
                >
                  Open Customer Chat
                </button>
              </div>

              {activeConv && (
                <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                  <span style={{ fontSize: 12, color: "var(--muted)" }}>
                    Mode: <strong>{activeConv.human_takeover ? "Human Ops" : "AI Agent"}</strong>
                  </span>
                  {!activeConv.human_takeover ? (
                    <button
                      className="btn"
                      style={{ fontSize: 12, padding: "5px 10px" }}
                      onClick={() => handleTakeover(true)}
                      disabled={busy || Boolean(activeConv.opted_out)}
                    >
                      Take Over Conversation
                    </button>
                  ) : (
                    <button
                      className="btn btn-secondary"
                      style={{ fontSize: 12, padding: "5px 10px" }}
                      onClick={() => handleTakeover(false)}
                      disabled={busy}
                    >
                      Return to AI Agent
                    </button>
                  )}
                </div>
              )}

              <div>
                <h4 style={{ margin: "0 0 8px 0", fontSize: 13 }}>Conversation</h4>
                {!activeConv || activeConv.messages.length === 0 ? (
                  <div style={{ fontSize: 12, color: "var(--muted)" }}>No messages yet.</div>
                ) : (
                  <div
                    style={{
                      display: "flex",
                      flexDirection: "column",
                      gap: 8,
                      maxHeight: 260,
                      overflowY: "auto",
                      padding: 10,
                      background: "#f8fafc",
                      borderRadius: 8,
                      border: "1px solid var(--border)",
                    }}
                  >
                    {activeConv.messages.map((m) => (
                      <div key={m.id} className={`msg msg-${m.sender}`}>
                        <div>{m.text}</div>
                        <div className="msg-meta">
                          {m.sender.toUpperCase()} {m.intent ? `• ${m.intent}` : ""}
                        </div>
                      </div>
                    ))}
                  </div>
                )}

                {activeConv && (
                  <form onSubmit={handleOpsReply} style={{ display: "flex", gap: 8, marginTop: 8 }}>
                    <input
                      placeholder={
                        activeConv.opted_out
                          ? "Customer opted out (STOP) — messaging blocked"
                          : "Send reply as operations staff..."
                      }
                      value={opsText}
                      onChange={(e) => setOpsText(e.target.value)}
                      disabled={busy || Boolean(activeConv.opted_out)}
                      style={{ flex: 1 }}
                    />
                    <button
                      className="btn"
                      type="submit"
                      disabled={busy || Boolean(activeConv.opted_out) || !opsText.trim()}
                    >
                      Reply
                    </button>
                  </form>
                )}
              </div>

              <div>
                <h4 style={{ margin: "0 0 8px 0", fontSize: 13 }}>Shipment Event Timeline</h4>
                <ul className="timeline">
                  {detail.timeline.map((t, idx) => (
                    <li key={idx}>
                      <strong>{t.event}</strong>{" "}
                      <span style={{ color: "var(--muted)" }}>({t.source})</span>
                      {t.detail && <div style={{ color: "var(--muted)" }}>{t.detail}</div>}
                    </li>
                  ))}
                </ul>
              </div>

              {detail.outbox && detail.outbox.length > 0 && (
                <div>
                  <h4 style={{ margin: "0 0 8px 0", fontSize: 13 }}>
                    Write-Back Outbox (Idempotency)
                  </h4>
                  <ul className="timeline">
                    {detail.outbox.map((o) => (
                      <li key={o.idempotency_key}>
                        <strong>{o.action.toUpperCase()}</strong>{" "}
                        <span
                          className={`badge badge-${o.status === "verified" || o.status === "succeeded" ? "resolved" : o.status === "failed" ? "rto" : "open"}`}
                        >
                          {o.status}
                        </span>{" "}
                        <span style={{ color: "var(--muted)" }}>
                          • {o.attempts} attempt{o.attempts === 1 ? "" : "s"}
                        </span>
                        <div style={{ color: "var(--muted)", fontFamily: "monospace", fontSize: 11 }}>
                          {o.idempotency_key}
                        </div>
                        {o.last_error && (
                          <div style={{ color: "var(--danger)", fontSize: 11 }}>{o.last_error}</div>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
