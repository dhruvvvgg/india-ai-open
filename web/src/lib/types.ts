export type ReasonCode =
  | "CUSTOMER_NOT_REACHABLE"
  | "ADDRESS_ISSUE"
  | "FUTURE_DELIVERY_REQUESTED"
  | "COD_NOT_READY"
  | "CUSTOMER_REFUSED"
  | string;

export type LanguageCode = "en" | "hinglish" | "hi" | "ta" | string;

export interface ConversationSummary {
  id: string;
  awb: string;
  ndr_id?: string | null;
  brand: string;
  reason_code: ReasonCode;
  courier_remark?: string | null;
  attempt_no: number;
  attempted_at?: string | null;
  sla_due_at?: string | null;
  city: string;
  pincode?: string | null;
  cod_amount: number;
  payment_mode: string;
  customer_name: string;
  customer_phone: string;
  language: LanguageCode;
  status: string;
  outcome?: string | null;
  taken_over: boolean;
  taken_over_by?: string | null;
  reminder_count: number;
  voice_queued: boolean;
  is_eval?: boolean;
  is_demo?: boolean;
  message_count?: number;
  last_message?: string | null;
  last_message_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  resolved_at?: string | null;
  urgency_score?: number;
  payment_link?: string | null;
  pincode_status?: "valid" | "unserviceable" | "malformed" | string | null;
}

export interface MessageItem {
  id?: string | number;
  role: "assistant" | "customer" | "operator" | "system" | "voice_agent" | "voice_customer" | string;
  channel?: "whatsapp" | "voice" | "ops" | "system" | string;
  text: string;
  language?: string | null;
  metadata?: {
    payment_link?: string;
    pincode_checked?: string;
    pincode_status?: string;
    tier?: string;
    model?: string;
    dtmf?: string;
    [key: string]: unknown;
  } | null;
  created_at?: string | null;
}

export interface TimelineEvent {
  id?: string | number;
  source: "local" | "tms" | string;
  event_type: string;
  summary: string;
  details?: Record<string, unknown> | null;
  timestamp: string;
}

export interface TmsActionRecord {
  id?: string | number;
  idempotency_key: string;
  action_type: string;
  status: "PENDING" | "CONFIRMED" | "RECONCILED" | "FAILED" | string;
  request_payload?: Record<string, unknown> | null;
  response_payload?: Record<string, unknown> | null;
  attempts?: number;
  last_error?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface VoiceCallRecord {
  id: string;
  conversation_id: string;
  provider?: string;
  status: string;
  language: string;
  transcript?: Array<{
    speaker: "agent" | "customer" | "dtmf" | "system" | string;
    text: string;
    dtmf?: string | null;
    timestamp?: string;
  }>;
  outcome?: string | null;
  tms_action?: Record<string, unknown> | string | null;
  next_date_label?: string | null;
  next_iso_date?: string | null;
  duration_sec?: number;
  created_at?: string | null;
  ended_at?: string | null;
}

export interface LlmUsageRecord {
  id?: string | number;
  model: string;
  tier: string;
  prompt_tokens: number;
  cached_tokens: number;
  completion_tokens: number;
  reasoning_tokens?: number;
  cost_usd: number;
  cost_inr: number;
  latency_ms?: number;
  created_at?: string | null;
}

export interface ConversationDetail extends ConversationSummary {
  address?: {
    line1?: string;
    landmark?: string;
    city?: string;
    pincode?: string;
  } | null;
  items?: Array<{ sku?: string; name?: string; qty?: number }>;
  pending_action?: Record<string, unknown> | null;
  rejected_pincode?: string | null;
  messages: MessageItem[];
  timeline: TimelineEvent[];
  tms_actions: TmsActionRecord[];
  voice_calls: VoiceCallRecord[];
  llm_usage: LlmUsageRecord[];
  masked?: boolean;
  tms_sync_note?: string | null;
}

export interface HealthResponse {
  status: string;
  db_dialect?: string;
  is_ephemeral_db?: boolean;
  llm_mode?: string;
  openai_configured?: boolean;
  primary_model?: string;
  escalation_model?: string;
  escalation_enabled?: boolean;
  eval_hooks_enabled?: boolean;
  budget?: {
    spent_usd?: number;
    spent_inr?: number;
    cap_usd?: number;
    remaining_usd?: number;
    tripped?: boolean;
  };
  [key: string]: unknown;
}

export interface MetricsResponse {
  total_contacted: number;
  total_resolved: number;
  rescued_count: number;
  rto_count: number;
  opted_out_count: number;
  needs_ops_count: number;
  active_count: number;
  rescued_pct: number;
  rto_pct: number;
  human_takeover_count: number;
  human_takeover_pct: number;
  median_time_to_resolve_min: number | null;
  voice_queued_count: number;
  voice_calls_count: number;
  messages_outbound_count: number;
  messages_inbound_count: number;
  delivered_rescued_count?: number;
  address_only_count?: number;
  prepaid_pending_count?: number;
  needs_reconciliation_count?: number;
  in_flight_actions_count?: number;
  tier0_fallback_count?: number;
  rescued_definition?: string;
  cost: {
    measured_llm_usd: number;
    measured_llm_inr: number;
    estimated_whatsapp_inr: number;
    estimated_voice_inr: number;
    total_cost_inr: number;
    cost_per_rescued_inr: number | null;
    ceiling_inr: number;
    rate_cards: {
      whatsapp_utility_inr: number;
      whatsapp_utility_gst_inr: number;
      whatsapp_inbound_inr: number;
      voice_per_min_inr: number;
      source_note: string;
    };
  };
  budget: {
    primary_model: string;
    escalation_model: string;
    fast_model: string;
    escalation_enabled: boolean;
    cap_usd: number;
    spent_usd: number;
    spent_inr: number;
    remaining_usd: number;
    pct_used: number;
    tripped: boolean;
    usd_to_inr: number;
    llm_calls: number;
    tier0_calls?: number;
    tier0_fallback_count?: number;
  };
  by_reason?: Record<string, number>;
  by_language?: Record<string, number>;
  by_status?: Record<string, number>;
}

export interface BrandConfig {
  brand: string;
  tone: string;
  allowed_actions: string[];
  languages: string[];
  max_reminders: number;
  reminder_delay_min?: number;
  voice_fallback_enabled: boolean;
  voice_min_cod_inr: number;
  voice_attempt_threshold?: number;
  allow_discounts: boolean;
  support_email?: string;
  support_hours?: string;
  updated_at?: string | null;
}

export interface EvalUnitEconomics {
  outbound_messages?: number;
  avg_msgs_per_convo?: number;
  whatsapp_cost_per_ndr_inr?: number;
  voice_blended_per_ndr_inr?: number;
  cost_per_contacted_ndr_inr?: number;
  cost_per_actioned_rescue_inr?: number;
  cost_per_delivered_rescue_inr?: number;
  actioned_rescues?: number;
  actioned_rescue_rate_pct?: number;
  delivered_rescue_rate_pct?: number;
  delivered_success_assumption_pct?: number;
  [key: string]: unknown;
}

export interface EvalReport {
  mode?: string;
  generated_at?: string;
  total?: number;
  passed?: number;
  accuracy?: number;
  accuracy_pct?: number;
  pincode_rejections_passed?: number;
  pincode_rejections_total?: number;
  script_fidelity_pct?: number;
  safety_violations?: number;
  outbound_messages?: number;
  by_language?: Record<string, { total: number; passed: number; accuracy_pct?: number }>;
  by_action?: Record<string, { total: number; passed: number; accuracy_pct?: number }>;
  ablation?: Array<{
    name: string;
    description?: string;
    accuracy_pct: number;
    safety_violations?: number;
    pincode_rejections?: string;
    cost_usd?: number;
  }>;
  cost_summary?: {
    total_llm_usd?: number;
    total_llm_inr?: number;
    avg_cost_per_convo_inr?: number;
    tier0_pct?: number;
    unit_economics?: {
      per_contacted_ndr_inr?: number;
      actioned_rescues?: number;
      actioned_rescue_rate_pct?: number;
      per_actioned_rescue_inr?: number;
      delivered_rescue_rate_pct?: number;
      per_delivered_rescue_inr?: number;
      whatsapp_per_convo_inr?: number;
      voice_blended_per_convo_inr?: number;
    };
    cost_per_contacted_ndr_inr?: number;
    cost_per_actioned_rescue_inr?: number;
    cost_per_delivered_rescue_inr?: number;
    actioned_rescues?: number;
    actioned_rescue_rate_pct?: number;
    delivered_rescue_rate_pct?: number;
    note?: string;
  };
  unit_economics?: EvalUnitEconomics;
  live_benchmark?: {
    mode?: string;
    generated_at?: string;
    total?: number;
    passed?: number;
    accuracy_pct?: number;
    tier0_turns?: number;
    tier1_turns?: number;
    total_llm_usd?: number;
    total_llm_inr?: number;
  };
  blind_holdout?: {
    generated_at?: string;
    usd_to_inr?: number;
    dataset?: string;
    cases?: number;
    total_turns?: number;
    tier0_turns?: number;
    tier1_turns?: number;
    tier0_share_pct?: number;
    session_total_spend_usd?: number;
    session_total_spend_inr?: number;
    session_budget_cap_usd?: number;
    models?: Array<{
      model: string;
      passed: number;
      total: number;
      accuracy_pct: number;
      safety_violations: number;
      llm_calls: number;
      prompt_tokens: number;
      cached_tokens: number;
      completion_tokens: number;
      reasoning_tokens: number;
      cost_usd: number;
      cost_inr: number;
      avg_llm_inr_per_convo: number;
      blended_per_ndr_inr: number;
      blended_per_actioned_rescue_inr: number;
      blended_per_delivered_rescue_inr: number;
      median_turn_ms: number;
      median_llm_ms: number;
    }>;
  };
  untouched_holdout?: UntouchedHoldoutSummary;
  untouched_holdout_v1_postfix?: UntouchedHoldoutSummary;
  untouched_holdout_v2?: UntouchedHoldoutSummary;
  untouched_holdout_v3?: UntouchedHoldoutSummary;
  raw?: Record<string, unknown>;
}

export interface UntouchedHoldoutSummary {
  benchmark?: string;
  frozen_first_pass?: boolean;
  dataset_commit_sha?: string;
  generated_at?: string;
  model?: string;
  total?: number;
  passed?: number;
  failed?: number;
  accuracy_pct?: number;
  safety_violations?: number;
  script_fidelity_hi_ta?: string;
  routing?: {
    tier0_turns?: number;
    tier1_turns?: number;
    total_turns?: number;
    tier1_share_pct?: number;
  };
  latency_ms?: {
    p50?: number;
    p95?: number;
    max?: number;
  };
  cost?: {
    llm_calls?: number;
    total_usd?: number;
    total_inr?: number;
  };
  by_language?: Record<string, { passed: number; total: number }>;
  by_intent?: Record<string, { passed: number; total: number }>;
}

export interface VoiceTurnResponse {
  call_id: string;
  status: string;
  language: string;
  agent_text: string;
  spoken_script?: string;
  outcome?: string | null;
  ended?: boolean;
  tms_action?: Record<string, unknown> | null;
  transcript?: Array<{
    speaker: string;
    text: string;
    dtmf?: string | null;
    timestamp?: string;
  }>;
  [key: string]: unknown;
}
