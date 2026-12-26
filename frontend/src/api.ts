export interface ChatMessage {
  id: number;
  sender: "bot" | "customer" | "ops" | "system";
  text: string;
  intent?: string | null;
  created_at: string;
}

export interface ShipmentSummary {
  awb: string;
  ndr_id?: string | null;
  brand: string;
  reason_code: string;
  courier_remark?: string | null;
  attempt_no?: number;
  payment_mode: string;
  cod_amount: number;
  customer_name?: string;
  customer_phone_masked?: string;
  preferred_language?: string;
  address_line1?: string | null;
  address_landmark?: string | null;
  address_city?: string | null;
  address_pincode?: string | null;
  tms_status: string;
  next_attempt_date?: string | null;
  next_attempt_slot?: string | null;
  payment_link?: string | null;
  opted_out: boolean | number;
  resolution_status: string;
  resolved_action?: string | null;
  resolved_at?: string | null;
  updated_at?: string;
  latest_conversation_id?: string | null;
  human_takeover?: number | null;
  escalated_to_ops?: number | null;
}

export interface ConversationState {
  conversation_id: string;
  awb: string;
  language: string;
  state: string;
  pending_action?: string | null;
  reminder_sent: boolean;
  escalated_to_ops: boolean;
  escalation_reason?: string | null;
  human_takeover: boolean;
  opted_out: boolean;
  closed: boolean;
  shipment: ShipmentSummary | null;
  messages: ChatMessage[];
  last_action?: string;
}

export interface TimelineEvent {
  event: string;
  detail: string;
  source: string;
  event_at: string;
}

export interface OutboxItem {
  idempotency_key: string;
  action: string;
  status: string;
  attempts: number;
  last_error?: string | null;
  updated_at: string;
}

export interface ShipmentDetail {
  shipment: ShipmentSummary;
  timeline: TimelineEvent[];
  outbox?: OutboxItem[];
  conversations: Array<{
    id: string;
    language: string;
    state: string;
    reminder_sent: number;
    escalated_to_ops: number;
    escalation_reason?: string | null;
    human_takeover: number;
    opted_out: number;
    closed: number;
    created_at: string;
    messages: ChatMessage[];
  }>;
}

export interface OpsMetrics {
  total_shipments: number;
  contacted_count: number;
  resolved_count: number;
  rto_count: number;
  opted_out_count: number;
  escalated_count: number;
  rescued_percentage: number;
  median_resolution_seconds: number | null;
  total_ai_cost_inr: number;
  cost_per_rescued_inr: number;
  by_reason: Record<string, number>;
  by_status: Record<string, number>;
}

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(body.detail || `Request failed (${res.status})`);
  }
  return res.json();
}

export const api = {
  startChat: (payload: {
    awb?: string;
    reason_code?: string;
    language?: string;
    brand?: string;
    cod_amount?: number;
    create_sandbox_ndr?: boolean;
  }) => req<ConversationState>("/api/chat/start", { method: "POST", body: JSON.stringify(payload) }),
  getChat: (id: string) => req<ConversationState>(`/api/chat/${id}`),
  sendChat: (id: string, text: string) =>
    req<ConversationState>(`/api/chat/${id}/messages`, { method: "POST", body: JSON.stringify({ text }) }),
  stopChat: (id: string) =>
    req<ConversationState>(`/api/chat/${id}/stop`, { method: "POST" }),
  sendReminder: (id: string) =>
    req<ConversationState>(`/api/chat/${id}/reminder`, { method: "POST" }),
  listShipments: (params: { reason_code?: string; status?: string; search?: string }) => {
    const qs = new URLSearchParams();
    if (params.reason_code && params.reason_code !== "all") qs.set("reason_code", params.reason_code);
    if (params.status && params.status !== "all") qs.set("status", params.status);
    if (params.search) qs.set("search", params.search);
    return req<{ items: ShipmentSummary[] }>(`/api/ops/shipments?${qs.toString()}`);
  },
  getShipmentDetail: (awb: string) => req<ShipmentDetail>(`/api/ops/shipments/${awb}`),
  setTakeover: (convId: string, enabled: boolean) =>
    req<{ conversation_id: string; human_takeover: boolean }>(
      `/api/ops/conversations/${convId}/takeover`,
      { method: "POST", body: JSON.stringify({ enabled }) }
    ),
  opsReply: (convId: string, text: string) =>
    req<{ ok: boolean }>(`/api/ops/conversations/${convId}/reply`, {
      method: "POST",
      body: JSON.stringify({ text }),
    }),
  getMetrics: () => req<OpsMetrics>("/api/ops/metrics"),
  syncNdrs: (maxPages = 1, startConversations = false) =>
    req<{ synced: number; conversations_started: number }>("/api/ops/sync-ndrs", {
      method: "POST",
      body: JSON.stringify({ max_pages: maxPages, start_conversations: startConversations }),
    }),
};
