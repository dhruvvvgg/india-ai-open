import type {
  BrandConfig,
  ConversationDetail,
  ConversationSummary,
  EvalReport,
  HealthResponse,
  MetricsResponse,
  VoiceCallRecord,
  VoiceTurnResponse,
} from "./types";

const API_BASE = (process.env.NEXT_PUBLIC_API_BASE || "").replace(/\/$/, "");

export function apiUrl(path: string): string {
  const clean = path.startsWith("/") ? path : `/${path}`;
  return `${API_BASE}${clean}`;
}

export class ApiError extends Error {
  status: number;
  body: unknown;

  constructor(message: string, status: number, body: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = {
    ...(init?.headers as Record<string, string>),
  };
  if (init?.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const res = await fetch(apiUrl(path), {
    ...init,
    headers,
    cache: "no-store",
  });
  const text = await res.text();
  let json: unknown = null;
  if (text) {
    try {
      json = JSON.parse(text);
    } catch {
      json = text;
    }
  }
  if (!res.ok) {
    const detail =
      json && typeof json === "object" && "detail" in json
        ? String((json as { detail: unknown }).detail)
        : json && typeof json === "object" && "error" in json
          ? String((json as { error: unknown }).error)
          : `Request failed (${res.status})`;
    throw new ApiError(detail, res.status, json);
  }
  return json as T;
}

export interface ConversationFilterParams {
  status?: string;
  reason_code?: string;
  brand?: string;
  city?: string;
  language?: string;
  attempt_no?: string;
  search?: string;
  limit?: number;
}

function normalizeConversationSummary(raw: Record<string, unknown>): ConversationSummary {
  const addr = (raw.address as Record<string, unknown> | undefined) || {};
  const cust = (raw.customer as Record<string, unknown> | undefined) || {};
  return {
    id: String(raw.id ?? raw.conversation_id ?? ""),
    awb: String(raw.awb ?? ""),
    ndr_id: raw.ndr_id ? String(raw.ndr_id) : null,
    brand: String(raw.brand ?? "default"),
    reason_code: String(raw.reason_code ?? ""),
    courier_remark: raw.courier_remark ? String(raw.courier_remark) : null,
    attempt_no: Number(raw.attempt_no ?? 1),
    attempted_at: raw.attempted_at ? String(raw.attempted_at) : null,
    sla_due_at: raw.sla_due_at ? String(raw.sla_due_at) : null,
    city: String(raw.city ?? addr.city ?? ""),
    pincode: raw.pincode ? String(raw.pincode) : addr.pincode ? String(addr.pincode) : null,
    cod_amount: Number(raw.cod_amount ?? 0),
    payment_mode: String(raw.payment_mode ?? "COD"),
    customer_name: String(raw.customer_name ?? cust.name ?? "Customer"),
    customer_phone: String(raw.customer_phone ?? cust.phone ?? ""),
    language: String(raw.language ?? "en"),
    status: String(raw.status ?? "OPEN"),
    outcome: raw.outcome ? String(raw.outcome) : null,
    taken_over: Boolean(raw.taken_over),
    taken_over_by: raw.taken_over_by ? String(raw.taken_over_by) : null,
    reminder_count: Number(raw.reminder_count ?? 0),
    voice_queued: Boolean(raw.voice_queued),
    is_eval: Boolean(raw.is_eval),
    is_demo: Boolean(raw.is_demo),
    message_count: raw.message_count !== undefined ? Number(raw.message_count) : undefined,
    last_message: raw.last_message ? String(raw.last_message) : null,
    last_message_at: raw.last_message_at ? String(raw.last_message_at) : null,
    created_at: raw.created_at ? String(raw.created_at) : null,
    updated_at: raw.updated_at ? String(raw.updated_at) : null,
    resolved_at: raw.resolved_at ? String(raw.resolved_at) : null,
    urgency_score: raw.urgency_score !== undefined ? Number(raw.urgency_score) : undefined,
    payment_link: raw.payment_link ? String(raw.payment_link) : null,
    pincode_status: raw.pincode_status ? String(raw.pincode_status) : null,
  };
}

function normalizeConversationDetail(raw: Record<string, unknown>): ConversationDetail {
  const convObj = (raw.conversation as Record<string, unknown> | undefined) || raw;
  const summary = normalizeConversationSummary({ ...convObj, ...raw, id: convObj.id ?? raw.id ?? raw.conversation_id });
  const rawMsgs = Array.isArray(raw.messages) ? raw.messages : Array.isArray(convObj.messages) ? convObj.messages : [];
  const rawTimeline = Array.isArray(raw.timeline) ? raw.timeline : [];
  const rawActions = Array.isArray(raw.tms_actions) ? raw.tms_actions : [];
  const rawCalls = Array.isArray(raw.voice_calls) ? raw.voice_calls : [];
  const rawUsage = Array.isArray(raw.llm_usage) ? raw.llm_usage : [];

  return {
    ...summary,
    address: (convObj.address ?? raw.address ?? null) as ConversationDetail["address"],
    items: (convObj.items ?? raw.items ?? []) as ConversationDetail["items"],
    pending_action: (convObj.pending_action ?? raw.pending_action ?? null) as Record<string, unknown> | null,
    rejected_pincode: raw.rejected_pincode ? String(raw.rejected_pincode) : convObj.rejected_pincode ? String(convObj.rejected_pincode) : null,
    masked: raw.masked !== undefined ? Boolean(raw.masked) : true,
    tms_sync_note: raw.tms_sync_note ? String(raw.tms_sync_note) : null,
    messages: rawMsgs.map((m: Record<string, unknown>) => ({
      id: (m.id as string | number | undefined) ?? undefined,
      role: String(m.role ?? m.sender ?? "system"),
      channel: String(m.channel ?? "whatsapp"),
      text: String(m.text ?? m.content ?? ""),
      language: m.language ? String(m.language) : null,
      metadata: (m.metadata ?? m.meta ?? null) as Record<string, unknown> | null,
      created_at: m.created_at ? String(m.created_at) : m.timestamp ? String(m.timestamp) : null,
    })),
    timeline: rawTimeline.map((t: Record<string, unknown>) => ({
      id: (t.id as string | number | undefined) ?? undefined,
      source: String(t.source ?? "local"),
      event_type: String(t.event_type ?? t.type ?? "event"),
      summary: String(t.summary ?? t.message ?? t.description ?? t.event_type ?? "Event"),
      details: (t.details ?? t.payload ?? null) as Record<string, unknown> | null,
      timestamp: String(t.timestamp ?? t.created_at ?? t.at ?? ""),
    })),
    tms_actions: rawActions.map((a: Record<string, unknown>) => ({
      id: (a.id as string | number | undefined) ?? undefined,
      idempotency_key: String(a.idempotency_key ?? ""),
      action_type: String(a.action_type ?? ""),
      status: String(a.status ?? "PENDING"),
      request_payload: (a.request_payload ?? a.request_json ?? null) as Record<string, unknown> | null,
      response_payload: (a.response_payload ?? a.response_json ?? null) as Record<string, unknown> | null,
      attempts: a.attempts !== undefined ? Number(a.attempts) : undefined,
      last_error: a.last_error ? String(a.last_error) : null,
      created_at: a.created_at ? String(a.created_at) : null,
      updated_at: a.updated_at ? String(a.updated_at) : null,
    })),
    voice_calls: rawCalls.map((c: Record<string, unknown>) => ({
      id: String(c.id ?? c.call_id ?? ""),
      conversation_id: String(c.conversation_id ?? summary.id),
      provider: c.provider ? String(c.provider) : "simulator",
      status: String(c.status ?? "ended"),
      language: String(c.language ?? summary.language),
      transcript: Array.isArray(c.transcript) ? c.transcript : [],
      outcome: c.outcome ? String(c.outcome) : null,
      tms_action: (c.tms_action ?? null) as Record<string, unknown> | null,
      duration_sec: c.duration_sec !== undefined ? Number(c.duration_sec) : undefined,
      created_at: c.created_at ? String(c.created_at) : null,
      ended_at: c.ended_at ? String(c.ended_at) : null,
    })),
    llm_usage: rawUsage.map((u: Record<string, unknown>) => ({
      id: (u.id as string | number | undefined) ?? undefined,
      model: String(u.model ?? ""),
      tier: String(u.tier ?? ""),
      prompt_tokens: Number(u.prompt_tokens ?? 0),
      cached_tokens: Number(u.cached_tokens ?? 0),
      completion_tokens: Number(u.completion_tokens ?? 0),
      reasoning_tokens: Number(u.reasoning_tokens ?? 0),
      cost_usd: Number(u.cost_usd ?? 0),
      cost_inr: Number(u.cost_inr ?? 0),
      latency_ms: u.latency_ms !== undefined ? Number(u.latency_ms) : undefined,
      created_at: u.created_at ? String(u.created_at) : null,
    })),
  };
}

function normalizeMetrics(raw: Record<string, unknown>): MetricsResponse {
  const costRaw = (raw.cost as Record<string, unknown> | undefined) || {};
  const rateCardsRaw = (costRaw.rate_cards as Record<string, unknown> | undefined) || {};
  const budgetRaw = (raw.budget as Record<string, unknown> | undefined) || (raw.llm_budget as Record<string, unknown> | undefined) || {};
  const totalContacted = Number(raw.total_contacted ?? raw.contacted ?? 0);
  const totalResolved = Number(raw.total_resolved ?? raw.resolved ?? 0);
  const rescuedCount = Number(raw.rescued_count ?? raw.rescued ?? 0);
  const rtoCount = Number(raw.rto_count ?? raw.rto ?? 0);
  const humanCount = Number(raw.human_takeover_count ?? raw.takeover_count ?? 0);

  const capUsd = Number(budgetRaw.cap_usd ?? budgetRaw.max_spend_usd ?? 2.0);
  const spentUsd = Number(budgetRaw.spent_usd ?? costRaw.measured_llm_usd ?? 0);
  const usdToInr = Number(budgetRaw.usd_to_inr ?? 92.59);

  return {
    total_contacted: totalContacted,
    total_resolved: totalResolved,
    rescued_count: rescuedCount,
    rto_count: rtoCount,
    opted_out_count: Number(raw.opted_out_count ?? 0),
    needs_ops_count: Number(raw.needs_ops_count ?? 0),
    active_count: Number(raw.active_count ?? Math.max(0, totalContacted - totalResolved)),
    rescued_pct: Number(raw.rescued_pct ?? (totalContacted > 0 ? (rescuedCount / totalContacted) * 100 : 0)),
    rto_pct: Number(raw.rto_pct ?? (totalContacted > 0 ? (rtoCount / totalContacted) * 100 : 0)),
    human_takeover_count: humanCount,
    human_takeover_pct: Number(raw.human_takeover_pct ?? (totalContacted > 0 ? (humanCount / totalContacted) * 100 : 0)),
    median_time_to_resolve_min:
      raw.median_time_to_resolve_min !== undefined && raw.median_time_to_resolve_min !== null
        ? Number(raw.median_time_to_resolve_min)
        : null,
    voice_queued_count: Number(raw.voice_queued_count ?? 0),
    voice_calls_count: Number(raw.voice_calls_count ?? 0),
    messages_outbound_count: Number(raw.messages_outbound_count ?? 0),
    messages_inbound_count: Number(raw.messages_inbound_count ?? 0),
    cost: {
      measured_llm_usd: Number(costRaw.measured_llm_usd ?? raw.measured_llm_usd ?? spentUsd),
      measured_llm_inr: Number(costRaw.measured_llm_inr ?? raw.measured_llm_inr ?? spentUsd * usdToInr),
      estimated_whatsapp_inr: Number(costRaw.estimated_whatsapp_inr ?? raw.estimated_whatsapp_inr ?? 0),
      estimated_voice_inr: Number(costRaw.estimated_voice_inr ?? raw.estimated_voice_inr ?? 0),
      total_cost_inr: Number(costRaw.total_cost_inr ?? raw.total_cost_inr ?? 0),
      cost_per_rescued_inr:
        costRaw.cost_per_rescued_inr !== undefined && costRaw.cost_per_rescued_inr !== null
          ? Number(costRaw.cost_per_rescued_inr)
          : raw.cost_per_rescued_inr !== undefined && raw.cost_per_rescued_inr !== null
            ? Number(raw.cost_per_rescued_inr)
            : null,
      ceiling_inr: Number(costRaw.ceiling_inr ?? 10.0),
      rate_cards: {
        whatsapp_utility_inr: Number(rateCardsRaw.whatsapp_utility_inr ?? 0.115),
        whatsapp_utility_gst_inr: Number(rateCardsRaw.whatsapp_utility_gst_inr ?? 0.1357),
        whatsapp_inbound_inr: Number(rateCardsRaw.whatsapp_inbound_inr ?? 0),
        voice_per_min_inr: Number(rateCardsRaw.voice_per_min_inr ?? 0.8),
        source_note: String(
          rateCardsRaw.source_note ??
            "Dec 2026 verified rate cards: Meta WhatsApp India utility INR 0.115/msg (~INR 0.136 incl. 18% GST), inbound INR 0; Exotel outbound voice ~INR 0.80/min."
        ),
      },
    },
    budget: {
      primary_model: String(budgetRaw.primary_model ?? "gpt-6.2-sol"),
      escalation_model: String(budgetRaw.escalation_model ?? "gpt-6.3-astra"),
      fast_model: String(budgetRaw.fast_model ?? "gpt-6-luna"),
      escalation_enabled: Boolean(budgetRaw.escalation_enabled ?? false),
      cap_usd: capUsd,
      spent_usd: spentUsd,
      spent_inr: Number(budgetRaw.spent_inr ?? spentUsd * usdToInr),
      remaining_usd: Number(budgetRaw.remaining_usd ?? Math.max(0, capUsd - spentUsd)),
      pct_used: Number(budgetRaw.pct_used ?? (capUsd > 0 ? Math.min(100, (spentUsd / capUsd) * 100) : 0)),
      tripped: Boolean(budgetRaw.tripped ?? spentUsd >= capUsd),
      usd_to_inr: usdToInr,
      llm_calls: Number(budgetRaw.llm_calls ?? 0),
      tier0_calls: budgetRaw.tier0_calls !== undefined ? Number(budgetRaw.tier0_calls) : undefined,
    },
    by_reason: (raw.by_reason as Record<string, number> | undefined) || {},
    by_language: (raw.by_language as Record<string, number> | undefined) || {},
    by_status: (raw.by_status as Record<string, number> | undefined) || {},
  };
}

export const api = {
  health: () => request<HealthResponse>("/api/health"),

  listConversations: async (
    params: ConversationFilterParams = {},
    opts?: { signal?: AbortSignal }
  ): Promise<ConversationSummary[]> => {
    const qs = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && String(v).trim() !== "" && v !== "all") {
        qs.set(k, String(v));
      }
    });
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    const data = await request<unknown>(`/api/ops/conversations${suffix}`, { signal: opts?.signal });
    const list = Array.isArray(data)
      ? data
      : data && typeof data === "object" && "conversations" in data
        ? (data as { conversations: unknown[] }).conversations
        : data && typeof data === "object" && "items" in data
          ? (data as { items: unknown[] }).items
          : [];
    return (list as Record<string, unknown>[]).map(normalizeConversationSummary);
  },

  getConversation: async (
    id: string,
    unmask = false,
    opts?: { signal?: AbortSignal; adminToken?: string; reason?: string }
  ): Promise<ConversationDetail> => {
    const qs = new URLSearchParams();
    if (unmask) qs.set("unmask", "true");
    if (unmask && opts?.reason?.trim()) qs.set("reason", opts.reason.trim());
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    const headers: Record<string, string> = {};
    if (opts?.adminToken?.trim()) headers["X-Ops-Admin-Token"] = opts.adminToken.trim();
    if (opts?.reason?.trim()) headers["X-Ops-Reason"] = opts.reason.trim();
    const data = await request<Record<string, unknown>>(
      `/api/ops/conversations/${encodeURIComponent(id)}${suffix}`,
      { signal: opts?.signal, headers }
    );
    return normalizeConversationDetail(data);
  },

  takeover: (id: string, takenOver: boolean, operator = "Ops Lead") =>
    request<Record<string, unknown>>(`/api/ops/conversations/${encodeURIComponent(id)}/takeover`, {
      method: "POST",
      body: JSON.stringify({ taken_over: takenOver, operator }),
    }),

  operatorReply: (id: string, text: string, operator = "Ops Lead") =>
    request<Record<string, unknown>>(`/api/ops/conversations/${encodeURIComponent(id)}/reply`, {
      method: "POST",
      body: JSON.stringify({ text, operator }),
    }),

  manualAction: (id: string, actionType: string, payload: Record<string, unknown>) =>
    request<Record<string, unknown>>(`/api/ops/conversations/${encodeURIComponent(id)}/action`, {
      method: "POST",
      body: JSON.stringify({ action_type: actionType, payload }),
    }),

  triggerReminder: (id: string) =>
    request<Record<string, unknown>>(`/api/ops/conversations/${encodeURIComponent(id)}/reminder`, {
      method: "POST",
    }),

  syncTms: (payload: { tms_api_key?: string; limit?: number } = {}) =>
    request<{ synced?: number; created?: number; updated?: number; message?: string; [key: string]: unknown }>(
      "/api/ops/sync",
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),

  metrics: async (): Promise<MetricsResponse> => {
    const data = await request<Record<string, unknown>>("/api/ops/metrics");
    return normalizeMetrics(data);
  },

  listBrands: async (): Promise<BrandConfig[]> => {
    const data = await request<unknown>("/api/ops/brands");
    if (Array.isArray(data)) return data as BrandConfig[];
    if (data && typeof data === "object" && "brands" in data) {
      const b = (data as { brands: unknown }).brands;
      if (Array.isArray(b)) return b as BrandConfig[];
      if (b && typeof b === "object") return Object.values(b as Record<string, BrandConfig>);
    }
    return [];
  },

  updateBrand: (brand: string, config: Partial<BrandConfig>, adminToken?: string) =>
    request<BrandConfig>(`/api/ops/brands/${encodeURIComponent(brand)}`, {
      method: "PUT",
      headers: adminToken?.trim() ? { "X-Ops-Admin-Token": adminToken.trim() } : undefined,
      body: JSON.stringify(config),
    }),

  evalReport: () => request<EvalReport>("/api/ops/eval-report"),

  // Chat simulator endpoints
  listChatConversations: async (): Promise<ConversationSummary[]> => {
    const data = await request<unknown>("/api/chat/conversations");
    const list = Array.isArray(data)
      ? data
      : data && typeof data === "object" && "conversations" in data
        ? (data as { conversations: unknown[] }).conversations
        : [];
    return (list as Record<string, unknown>[]).map(normalizeConversationSummary);
  },

  spawnSandboxNdr: (payload: {
    reason_code: string;
    language?: string;
    brand?: string;
    city?: string;
    attempt_no?: number;
    cod_amount?: number;
    tms_api_key?: string;
  }) =>
    request<{
      conversation_id: string;
      awb?: string;
      is_demo?: boolean;
      messages?: Array<{ text: string }>;
      [key: string]: unknown;
    }>("/api/chat/spawn", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  sendChatMessage: (conversationId: string, text: string) =>
    request<{
      messages?: Array<{ text: string; metadata?: Record<string, unknown> }>;
      status?: string;
      outcome?: string;
      payment_link?: string;
      [key: string]: unknown;
    }>(`/api/chat/conversations/${encodeURIComponent(conversationId)}/messages`, {
      method: "POST",
      body: JSON.stringify({ text }),
    }),

  triggerChatReminder: (conversationId: string) =>
    request<Record<string, unknown>>(`/api/chat/conversations/${encodeURIComponent(conversationId)}/reminder`, {
      method: "POST",
    }),

  // Voice simulator endpoints
  startVoiceCall: (conversationId: string, language?: string) =>
    request<VoiceCallRecord & { call_id?: string; spoken_script?: string; agent_text?: string }>("/api/voice/calls", {
      method: "POST",
      body: JSON.stringify({ conversation_id: conversationId, language }),
    }),

  voiceTurn: (callId: string, payload: { dtmf?: string; text?: string; transcript?: string }) =>
    request<VoiceTurnResponse>(`/api/voice/calls/${encodeURIComponent(callId)}/turn`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getVoiceCall: (callId: string) => request<VoiceCallRecord>(`/api/voice/calls/${encodeURIComponent(callId)}`),
};
