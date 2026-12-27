"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  ArrowClockwise,
  ArrowsLeftRight,
  BellRinging,
  ChatCircleText,
  CheckCircle,
  Clock,
  Eye,
  EyeSlash,
  Gauge,
  Key,
  LockSimple,
  MagnifyingGlass,
  PaperPlaneRight,
  PhoneCall,
  ShieldCheck,
  UserSwitch,
  Warning,
  X,
} from "@phosphor-icons/react";
import { ApiError, api, type ConversationFilterParams } from "@/lib/api";
import type { ConversationDetail, ConversationSummary, MetricsResponse } from "@/lib/types";
import {
  ALL_BRANDS,
  ALL_CITIES,
  ALL_LANGUAGES,
  ALL_REASONS,
  formatAgeHours,
  formatINR,
  formatINRWhole,
  formatIST,
  formatUSD,
  getNextValidISTDateInfo,
  LANGUAGE_LABELS,
  REASON_LABELS,
} from "@/lib/format";
import {
  AttemptBadge,
  LanguageBadge,
  OutboxStatusBadge,
  ReasonBadge,
  StatusBadge,
} from "@/components/Badges";
import { WhatsAppThread } from "@/components/WhatsAppThread";
import { VoiceCallModal } from "@/components/VoiceCallModal";
import { useToast } from "@/components/Toast";

type DetailTab = "conversation" | "timeline" | "outbox";

function isMaskedValue(val: string | null | undefined): boolean {
  if (!val) return false;
  return val.includes("****") || val.toLowerCase().includes("(masked)");
}

function computeUrgencyScore(c: ConversationSummary): number {
  if (typeof c.urgency_score === "number") return c.urgency_score;
  const attemptWeight = c.attempt_no >= 2 ? 100000 : 0;
  const ref = c.sla_due_at || c.attempted_at || c.created_at;
  const ageMin = ref ? Math.max(0, (Date.now() - new Date(ref).getTime()) / 60000) : 0;
  return attemptWeight + Math.min(ageMin, 50000);
}

export default function ControlTowerPage() {
  const { pushToast } = useToast();

  const [metrics, setMetrics] = useState<MetricsResponse | null>(null);
  const [metricsError, setMetricsError] = useState<string | null>(null);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [activeTab, setActiveTab] = useState<DetailTab>("conversation");
  const [unmaskPII, setUnmaskPII] = useState(false);
  const [showUnmaskPopover, setShowUnmaskPopover] = useState(false);
  const [unmaskToken, setUnmaskToken] = useState("");
  const [unmaskReason, setUnmaskReason] = useState("");
  const [unmaskError, setUnmaskError] = useState<string | null>(null);

  const [loadingList, setLoadingList] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [showSyncModal, setShowSyncModal] = useState(false);
  const [syncApiKey, setSyncApiKey] = useState("");
  const [syncLimit, setSyncLimit] = useState(25);

  const [voiceModalOpen, setVoiceModalOpen] = useState(false);

  // Filters
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [filterStatus, setFilterStatus] = useState("all");
  const [filterReason, setFilterReason] = useState("all");
  const [filterBrand, setFilterBrand] = useState("all");
  const [filterCity, setFilterCity] = useState("all");
  const [filterLang, setFilterLang] = useState("all");
  const [filterAttempt, setFilterAttempt] = useState("all");
  const [needsAttentionOnly, setNeedsAttentionOnly] = useState(false);

  const listAbortRef = useRef<AbortController | null>(null);
  const detailAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedSearch(search), 250);
    return () => window.clearTimeout(t);
  }, [search]);

  // Operator controls
  const [opReply, setOpReply] = useState("");
  const [sendingOp, setSendingOp] = useState(false);
  const [manualActionType, setManualActionType] = useState("reattempt");
  const [manualDate, setManualDate] = useState(() => getNextValidISTDateInfo().isoDate);
  const [manualSlot, setManualSlot] = useState("morning");
  const [manualLine1, setManualLine1] = useState("");
  const [manualLandmark, setManualLandmark] = useState("");
  const [manualPincode, setManualPincode] = useState("");
  const [manualRtoReason, setManualRtoReason] = useState("CUSTOMER_REFUSED");
  const [submittingAction, setSubmittingAction] = useState(false);

  const needsAttentionInfo = useCallback((item: ConversationSummary): { flag: boolean; owner: string; nextAction: string } => {
    const outcome = (item.outcome || "").toUpperCase();
    const status = (item.status || "").toUpperCase();
    if (outcome === "NEEDS_RECONCILIATION") {
      return { flag: true, owner: "Ops Lead", nextAction: "Verify carrier GET /shipments before any retry" };
    }
    if (outcome === "CLOSE_POLITELY" || status === "ESCALATED") {
      return { flag: true, owner: "Support Lead", nextAction: "Manual callback or close ticket" };
    }
    if (status === "NEEDS_OPS") {
      return { flag: true, owner: item.taken_over_by || "Ops Queue", nextAction: item.voice_queued ? "Run voice follow-up or call" : "Review & resolve manually" };
    }
    if (item.attempt_no >= 2 && status === "OPEN") {
      return { flag: true, owner: "AI Agent (SLA 4h)", nextAction: "Await reply; max 1 reminder" };
    }
    return { flag: false, owner: "AI Agent", nextAction: "Monitoring" };
  }, []);

  const loadMetrics = useCallback(async () => {
    try {
      const m = await api.metrics();
      setMetrics(m);
      setMetricsError(null);
    } catch (err) {
      setMetricsError(err instanceof Error ? err.message : "Failed to load operational KPIs.");
    }
  }, []);

  const loadConversations = useCallback(async () => {
    listAbortRef.current?.abort();
    const ctrl = new AbortController();
    listAbortRef.current = ctrl;
    setLoadingList(true);
    try {
      const params: ConversationFilterParams = {
        status: filterStatus,
        reason_code: filterReason,
        brand: filterBrand,
        city: filterCity,
        language: filterLang,
        attempt_no: filterAttempt,
        search: debouncedSearch.trim() || undefined,
      };
      const rows = await api.listConversations(params, { signal: ctrl.signal });
      if (ctrl.signal.aborted) return;
      const sorted = [...rows].sort((a, b) => computeUrgencyScore(b) - computeUrgencyScore(a));
      setConversations(sorted);
      setSelectedId((prev) => {
        if (prev && sorted.some((r) => r.id === prev)) return prev;
        return sorted[0]?.id ?? null;
      });
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      if (ctrl.signal.aborted) return;
      pushToast("error", err instanceof Error ? err.message : "Failed to load NDR queue.");
    } finally {
      if (listAbortRef.current === ctrl) {
        setLoadingList(false);
      }
    }
  }, [debouncedSearch, filterAttempt, filterBrand, filterCity, filterLang, filterReason, filterStatus, pushToast]);

  const loadDetail = useCallback(
    async (id: string, unmask: boolean, tokenOverride?: string, reasonOverride?: string) => {
      detailAbortRef.current?.abort();
      const ctrl = new AbortController();
      detailAbortRef.current = ctrl;
      setLoadingDetail(true);
      try {
        const data = await api.getConversation(id, unmask, {
          signal: ctrl.signal,
          adminToken: tokenOverride ?? unmaskToken,
          reason: reasonOverride ?? unmaskReason,
        });
        if (ctrl.signal.aborted) return;
        setDetail(data);
        setUnmaskError(null);
        const rawLine1 = data.address?.line1 || "";
        const rawLandmark = data.address?.landmark || "";
        setManualLine1(!unmask || isMaskedValue(rawLine1) ? "" : rawLine1);
        setManualLandmark(!unmask || isMaskedValue(rawLandmark) ? "" : rawLandmark);
        setManualPincode(data.address?.pincode || data.pincode || "");
        return true;
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return false;
        if (ctrl.signal.aborted) return false;
        if (unmask && err instanceof ApiError && (err.status === 401 || err.status === 403)) {
          setUnmaskPII(false);
          setShowUnmaskPopover(true);
          setUnmaskError("Admin token required to unmask PII");
          return false;
        }
        pushToast("error", err instanceof Error ? err.message : "Failed to load conversation detail.");
        return false;
      } finally {
        if (detailAbortRef.current === ctrl) {
          setLoadingDetail(false);
        }
      }
    },
    [pushToast, unmaskReason, unmaskToken]
  );

  const openWalkthroughFixture = useCallback(
    async (awb: string, defaultTab: DetailTab = "timeline") => {
      try {
        const rows = await api.listConversations({ search: awb });
        const hit = rows.find((r) => r.awb === awb) || rows[0];
        if (!hit) {
          pushToast("info", `Fixture ${awb} not seeded yet. Click Refresh after startup.`);
          return;
        }
        setNeedsAttentionOnly(false);
        setSelectedId(hit.id);
        setActiveTab(defaultTab);
        await loadDetail(hit.id, unmaskPII);
      } catch (err) {
        pushToast("error", err instanceof Error ? err.message : `Could not open ${awb}`);
      }
    },
    [loadDetail, pushToast, unmaskPII]
  );

  useEffect(() => {
    void loadMetrics();
  }, [loadMetrics]);

  useEffect(() => {
    void loadConversations();
    return () => {
      listAbortRef.current?.abort();
    };
  }, [loadConversations]);

  useEffect(() => {
    if (selectedId) {
      void loadDetail(selectedId, unmaskPII);
    } else {
      setDetail(null);
    }
    return () => {
      detailAbortRef.current?.abort();
    };
  }, [selectedId, unmaskPII, loadDetail]);

  const refreshAll = useCallback(async () => {
    await Promise.all([loadMetrics(), loadConversations()]);
    if (selectedId) {
      await loadDetail(selectedId, unmaskPII);
    }
  }, [loadConversations, loadDetail, loadMetrics, selectedId, unmaskPII]);

  const handleSync = async () => {
    setSyncing(true);
    try {
      const payload: { tms_api_key?: string; limit?: number } = { limit: syncLimit };
      if (syncApiKey.trim()) payload.tms_api_key = syncApiKey.trim();
      const res = await api.syncTms(payload);
      const count = res.synced ?? res.created ?? 0;
      pushToast("success", `Synced ${count} NDR record(s) from TMS.`);
      setShowSyncModal(false);
      setSyncApiKey("");
      await refreshAll();
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "TMS sync failed.");
    } finally {
      setSyncing(false);
    }
  };

  const handleTakeover = async () => {
    if (!detail) return;
    const next = !detail.taken_over;
    try {
      await api.takeover(detail.id, next, "Ops Lead");
      pushToast("success", next ? "Human takeover enabled. Bot paused." : "Returned conversation to AI bot.");
      await refreshAll();
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Failed to toggle takeover.");
    }
  };

  const handleOperatorReply = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!detail || !opReply.trim()) return;
    setSendingOp(true);
    try {
      await api.operatorReply(detail.id, opReply.trim(), "Ops Lead");
      setOpReply("");
      pushToast("success", "Operator reply sent.");
      await loadDetail(detail.id, unmaskPII);
      await loadConversations();
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Failed to send operator reply.");
    } finally {
      setSendingOp(false);
    }
  };

  const handleManualAction = async () => {
    if (!detail) return;
    if (manualActionType === "address_update") {
      if (!manualLine1.trim() || isMaskedValue(manualLine1)) {
        pushToast("error", "Enter a real unmasked address line 1 before applying.");
        return;
      }
      if (!/^\d{6}$/.test(manualPincode.trim())) {
        pushToast("error", "Enter a valid 6-digit Indian pincode.");
        return;
      }
    }
    setSubmittingAction(true);
    try {
      let payload: Record<string, unknown> = {};
      if (manualActionType === "reattempt") {
        payload = { date: manualDate, slot: manualSlot };
      } else if (manualActionType === "address_update") {
        payload = {
          line1: manualLine1.trim(),
          landmark: manualLandmark.trim(),
          pincode: manualPincode.trim(),
        };
      } else if (manualActionType === "prepaid") {
        payload = { mode: "prepaid" };
      } else if (manualActionType === "rto") {
        payload = { reason: manualRtoReason };
      } else if (manualActionType === "opt_out") {
        payload = { reason: "ops_manual_opt_out" };
      }
      await api.manualAction(detail.id, manualActionType, payload);
      pushToast("success", `Manual action "${manualActionType}" submitted to TMS outbox.`);
      await refreshAll();
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Manual TMS action failed.");
    } finally {
      setSubmittingAction(false);
    }
  };

  const handleTriggerReminder = async () => {
    if (!detail) return;
    try {
      const res = await api.triggerReminder(detail.id);
      const msgs = Array.isArray(res.messages) ? res.messages : [];
      const status = String(res.status || "").toUpperCase();
      const outcome = String(res.outcome || "").toLowerCase();
      if (status === "NEEDS_OPS" || status === "ESCALATED" || outcome === "escalated" || res.voice_queued) {
        pushToast("info", "Escalated to human ops (max 1 reminder cap reached).");
      } else if (msgs.length > 0) {
        pushToast("success", "Reminder sent.");
      } else {
        pushToast("info", "No reminder needed for this conversation.");
      }
      await refreshAll();
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Reminder action failed.");
    }
  };

  const clearFilters = () => {
    setSearch("");
    setFilterStatus("all");
    setFilterReason("all");
    setFilterBrand("all");
    setFilterCity("all");
    setFilterLang("all");
    setFilterAttempt("all");
    setNeedsAttentionOnly(false);
  };

  const hasActiveFilters = useMemo(
    () =>
      needsAttentionOnly ||
      search.trim() !== "" ||
      filterStatus !== "all" ||
      filterReason !== "all" ||
      filterBrand !== "all" ||
      filterCity !== "all" ||
      filterLang !== "all" ||
      filterAttempt !== "all",
    [filterAttempt, filterBrand, filterCity, filterLang, filterReason, filterStatus, needsAttentionOnly, search]
  );

  const visibleConversations = useMemo(
    () => (needsAttentionOnly ? conversations.filter((c) => needsAttentionInfo(c).flag) : conversations),
    [conversations, needsAttentionInfo, needsAttentionOnly]
  );

  const attentionCount = useMemo(
    () => conversations.filter((c) => needsAttentionInfo(c).flag).length,
    [conversations, needsAttentionInfo]
  );

  const budgetPct = metrics ? Math.min(100, metrics.budget.pct_used) : 0;

  return (
    <div className="flex flex-col gap-3">
      {/* Page toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold tracking-tight text-ink">Ops Control Tower</h1>
          <p className="text-xs text-ink-subtle">
            Live NDR rescue queue ordered by attempt urgency and SLA age, with TMS idempotency outbox.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void openWalkthroughFixture("FIXTURE-ADDR-01", "conversation")}
            data-testid="fixture-addr-btn"
            className="control-btn"
            title="Synthetic demo: malformed 56003 -> Hindi 560038 (NDR) -> separate slot"
          >
            Fixture A: Address &rarr; Slot
          </button>
          <button
            type="button"
            onClick={() => void openWalkthroughFixture("FIXTURE-RITU-02", "timeline")}
            data-testid="fixture-ritu-btn"
            className="control-btn border-sla-amber-border bg-sla-amber-bg text-amber-900 dark:text-amber-200"
            title="Synthetic Ritu drill: 'kal' near 23:55 IST, idempotency trace, midnight blast radius"
          >
            Fixture B: Ritu Drill (Synthetic)
          </button>
          <button type="button" onClick={() => void refreshAll()} className="control-btn">
            <ArrowClockwise size={14} />
            Refresh
          </button>
          <button type="button" onClick={() => setShowSyncModal(true)} className="control-btn-primary">
            <ArrowsLeftRight size={14} weight="bold" />
            Sync NDRs from TMS
          </button>
        </div>
      </div>

      {metricsError && (
        <div
          role="alert"
          data-testid="metrics-error-banner"
          className="flex items-center justify-between gap-2 rounded-md border border-sla-red-border bg-sla-red-bg px-3 py-2 text-xs text-red-700 dark:text-red-300"
        >
          <span className="inline-flex items-center gap-1.5">
            <Warning size={14} weight="bold" className="shrink-0" />
            KPI metrics unavailable: {metricsError}
          </span>
          <button type="button" onClick={() => void loadMetrics()} className="font-medium underline">
            Retry
          </button>
        </div>
      )}

      {/* Top compact KPI strip */}
      <section aria-label="Operational KPIs" className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 xl:grid-cols-8">
        <div
          className="control-card px-3 py-2.5"
          title="Total non-eval NDR conversations started (excludes automated eval harness runs)."
        >
          <div className="text-[10px] font-medium uppercase tracking-wider text-ink-subtle">Contacted</div>
          <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-ink">
            {metrics ? metrics.total_contacted : metricsError ? "n/a" : "..."}
          </div>
          <div className="text-[10px] text-ink-subtle">{metrics ? `${metrics.active_count} active` : ""}</div>
        </div>

        <div
          className="control-card px-3 py-2.5"
          title="Closed conversations with terminal outcome (reattempt, address, prepaid link, RTO, opt-out, escalated)."
        >
          <div className="text-[10px] font-medium uppercase tracking-wider text-ink-subtle">Resolved</div>
          <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-ink">
            {metrics ? metrics.total_resolved : metricsError ? "n/a" : "..."}
          </div>
          <div className="text-[10px] text-ink-subtle">
            {metrics ? `${metrics.needs_ops_count} needs ops` : ""}
          </div>
        </div>

        <div
          className="control-card px-3 py-2.5"
          title={metrics?.rescued_definition || "Verified reattempt outcomes only. Excludes unverified/in-flight/reconciliation-pending writes, PREPAID_PENDING, and address-only edits."}
        >
          <div className="text-[10px] font-medium uppercase tracking-wider text-ink-subtle">Actioned Reattempt</div>
          <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-emerald-700 dark:text-emerald-400">
            {metrics ? `${metrics.rescued_pct.toFixed(1)}%` : metricsError ? "n/a" : "..."}
          </div>
          <div className="text-[10px] text-ink-subtle">
            {metrics
              ? `${metrics.rescued_count}/${metrics.total_contacted} | ${metrics.address_only_count ?? 0} addr | ${metrics.prepaid_pending_count ?? 0} link`
              : ""}
          </div>
        </div>

        <div
          className="control-card px-3 py-2.5"
          title="Physical delivery confirmation (POD) is not emitted by the mock TMS sandbox."
        >
          <div className="text-[10px] font-medium uppercase tracking-wider text-ink-subtle">Delivered Rescue</div>
          <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-ink-muted">
            {metrics ? `${metrics.delivered_rescued_count ?? 0}` : metricsError ? "n/a" : "..."}
          </div>
          <div className="text-[10px] text-ink-subtle">not observed in mock TMS</div>
        </div>

        <div
          className="control-card px-3 py-2.5"
          title="Confirmed customer returns (RTO_CONFIRMED) divided by total contacted NDRs."
        >
          <div className="text-[10px] font-medium uppercase tracking-wider text-ink-subtle">RTO %</div>
          <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-ink">
            {metrics ? `${metrics.rto_pct.toFixed(1)}%` : metricsError ? "n/a" : "..."}
          </div>
          <div className="text-[10px] text-ink-subtle">{metrics ? `${metrics.rto_count} RTO` : ""}</div>
        </div>

        <div
          className="control-card px-3 py-2.5"
          title="Median elapsed minutes from Conversation.created_at (opener sent) to Conversation.resolved_at (terminal action confirmed)."
        >
          <div className="text-[10px] font-medium uppercase tracking-wider text-ink-subtle">Median Resolve</div>
          <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-ink">
            {metrics
              ? metrics.median_time_to_resolve_min !== null
                ? `${metrics.median_time_to_resolve_min.toFixed(1)}m`
                : "n/a"
              : metricsError
                ? "n/a"
                : "..."}
          </div>
          <div className="text-[10px] text-ink-subtle">opener to outcome</div>
        </div>

        <div
          className="control-card px-3 py-2.5"
          title="Conversations paused for human takeover / operator handling."
        >
          <div className="text-[10px] font-medium uppercase tracking-wider text-ink-subtle">Human Takeover</div>
          <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-accent-text">
            {metrics ? `${metrics.human_takeover_pct.toFixed(1)}%` : metricsError ? "n/a" : "..."}
          </div>
          <div className="text-[10px] text-ink-subtle">
            {metrics ? `${metrics.human_takeover_count} paused | ${metrics.needs_reconciliation_count ?? 0} recon` : ""}
          </div>
        </div>

        <div
          className="control-card px-3 py-2.5"
          title="Tracked OpenAI spend (USD/INR) against the hard circuit-breaker cap. Tier 0 fallbacks are logged separately."
        >
          <div className="flex items-center justify-between text-[10px] font-medium uppercase tracking-wider text-ink-subtle">
            <span>LLM Budget</span>
            <Gauge size={12} />
          </div>
          <div className="mt-1 font-mono text-sm font-semibold tabular-nums text-ink">
            {metrics
              ? `${formatUSD(metrics.budget.spent_usd, 3)} / ${formatUSD(metrics.budget.cap_usd, 2)}`
              : metricsError
                ? "n/a"
                : "..."}
          </div>
          <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-surface-subtle">
            <div
              className={`h-full transition-[width] duration-300 ${
                metrics?.budget.tripped
                  ? "bg-red-600"
                  : budgetPct > 75
                    ? "bg-amber-500"
                    : "bg-accent"
              }`}
              style={{ width: `${Math.max(2, budgetPct)}%` }}
            />
          </div>
          <div className="mt-0.5 text-[10px] text-ink-subtle tabular-nums">
            {metrics ? `${metrics.tier0_fallback_count ?? metrics.budget.tier0_fallback_count ?? 0} fallbacks | ${formatINR(metrics.cost.cost_per_rescued_inr, 2)}/act` : ""}
          </div>
        </div>
      </section>

      {/* Main split workspace */}
      <div className="grid grid-cols-1 gap-3 lg:h-[calc(100dvh-230px)] lg:min-h-[540px] lg:grid-cols-12 lg:items-stretch">
        {/* Left NDR Queue */}
        <section
          data-testid="tower-left-pane"
          className="control-card flex min-h-0 flex-col overflow-hidden lg:col-span-5 lg:h-full xl:col-span-4"
        >
          <div className="shrink-0 border-b border-border p-3">
            <div className="relative">
              <MagnifyingGlass
                size={14}
                className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-subtle"
              />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search AWB, customer, pincode, brand..."
                aria-label="Search NDR queue"
                data-testid="tower-search-input"
                className="control-input pl-9 pr-3"
              />
            </div>

            <div className="mt-2 grid grid-cols-2 gap-1.5 sm:grid-cols-3">
              <select
                value={filterStatus}
                onChange={(e) => setFilterStatus(e.target.value)}
                aria-label="Filter by status"
                className="control-select"
              >
                <option value="all">All Status</option>
                <option value="OPEN">Open</option>
                <option value="RESOLVED">Resolved</option>
                <option value="RTO_CONFIRMED">RTO Confirmed</option>
                <option value="OPTED_OUT">Opted Out</option>
                <option value="ESCALATED">Escalated</option>
                <option value="NEEDS_OPS">Needs Ops</option>
              </select>

              <select
                value={filterReason}
                onChange={(e) => setFilterReason(e.target.value)}
                aria-label="Filter by reason code"
                className="control-select"
              >
                <option value="all">All Reasons</option>
                {ALL_REASONS.map((r) => (
                  <option key={r} value={r}>
                    {REASON_LABELS[r] || r}
                  </option>
                ))}
              </select>

              <select
                value={filterAttempt}
                onChange={(e) => setFilterAttempt(e.target.value)}
                aria-label="Filter by attempt number"
                className="control-select"
              >
                <option value="all">All Attempts</option>
                <option value="2">Attempt 2 (Urgent)</option>
                <option value="1">Attempt 1</option>
              </select>

              <select
                value={filterBrand}
                onChange={(e) => setFilterBrand(e.target.value)}
                aria-label="Filter by brand"
                className="control-select"
              >
                <option value="all">All Brands</option>
                {ALL_BRANDS.filter((b) => b !== "default").map((b) => (
                  <option key={b} value={b}>
                    {b}
                  </option>
                ))}
              </select>

              <select
                value={filterCity}
                onChange={(e) => setFilterCity(e.target.value)}
                aria-label="Filter by city"
                className="control-select"
              >
                <option value="all">All Cities</option>
                {ALL_CITIES.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>

              <select
                value={filterLang}
                onChange={(e) => setFilterLang(e.target.value)}
                aria-label="Filter by language"
                className="control-select"
              >
                <option value="all">All Languages</option>
                {ALL_LANGUAGES.map((l) => (
                  <option key={l} value={l}>
                    {LANGUAGE_LABELS[l] || l}
                  </option>
                ))}
              </select>
            </div>

            <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-ink-subtle">
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setNeedsAttentionOnly((v) => !v)}
                  data-testid="needs-attention-toggle"
                  className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition-colors ${
                    needsAttentionOnly
                      ? "border-sla-amber-border bg-sla-amber-bg text-amber-900 dark:text-amber-200"
                      : "border-border bg-surface text-ink-muted hover:bg-surface-subtle"
                  }`}
                >
                  <Warning size={11} weight="bold" />
                  Needs Attention ({attentionCount})
                </button>
                <span>{visibleConversations.length} shown</span>
              </div>
              {hasActiveFilters && (
                <button type="button" onClick={clearFilters} className="font-medium text-accent-text hover:underline">
                  Clear filters
                </button>
              )}
            </div>
          </div>

          <div className="ops-scroll min-h-0 flex-1 divide-y divide-border overflow-y-auto">
            {loadingList ? (
              <div className="p-6 text-center text-xs text-ink-subtle">Loading NDR queue...</div>
            ) : visibleConversations.length === 0 ? (
              <div className="flex flex-col items-center justify-center gap-3 px-5 py-10 text-center">
                <ShieldCheck size={28} className="text-ink-subtle" />
                <div>
                  <div className="text-sm font-medium text-ink">No matching NDR conversations</div>
                  <p className="mt-1 text-xs text-ink-subtle">
                    Sync live NDRs from the TMS sandbox, clear filters, or open the Chat &amp; Voice simulator.
                  </p>
                </div>
                <div className="flex flex-wrap items-center justify-center gap-2">
                  <button type="button" onClick={() => setShowSyncModal(true)} className="control-btn-primary">
                    Sync NDRs
                  </button>
                  <Link href="/chat/" className="control-btn">
                    <ChatCircleText size={14} />
                    Open Simulator
                  </Link>
                </div>
              </div>
            ) : (
              visibleConversations.map((item) => {
                const selected = item.id === selectedId;
                const attn = needsAttentionInfo(item);
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setSelectedId(item.id)}
                    data-testid={`queue-item-${item.awb}`}
                    className={`w-full px-3 py-2.5 text-left transition-colors ${
                      selected
                        ? "border-l-2 border-l-accent bg-accent-soft/60"
                        : "border-l-2 border-l-transparent hover:bg-surface-subtle"
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-mono text-xs font-semibold text-ink">{item.awb}</span>
                          <AttemptBadge attemptNo={item.attempt_no} />
                          <LanguageBadge language={item.language} />
                        </div>
                        <div className="mt-0.5 truncate text-[11px] text-ink-muted tabular-nums">
                          {item.brand} / {item.city || "India"} / {formatINRWhole(item.cod_amount)}
                        </div>
                      </div>
                      <span className="shrink-0 font-mono text-[10px] tabular-nums text-ink-subtle">
                        {formatAgeHours(item.attempted_at || item.created_at)}
                      </span>
                    </div>

                    <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                      <StatusBadge status={item.status} takenOver={item.taken_over} />
                      <ReasonBadge reason={item.reason_code} />
                      {item.voice_queued && (
                        <span className="inline-flex items-center gap-1 rounded border border-sla-amber-border bg-sla-amber-bg px-1.5 py-0.5 text-[10px] font-medium text-amber-800 dark:text-amber-300">
                          <PhoneCall size={10} weight="bold" />
                          Voice Queued
                        </span>
                      )}
                      {item.outcome === "NEEDS_RECONCILIATION" && (
                        <span className="inline-flex items-center gap-1 rounded border border-sla-red-border bg-sla-red-bg px-1.5 py-0.5 text-[10px] font-semibold text-red-800 dark:text-red-200">
                          Reconcile Needed (No Blind Retry)
                        </span>
                      )}
                    </div>
                    {attn.flag && (
                      <div className="mt-1.5 flex flex-wrap items-center justify-between gap-1 rounded bg-surface-subtle px-2 py-1 text-[10px] text-ink-muted">
                        <span>
                          <strong className="text-ink">Owner:</strong> {attn.owner}
                        </span>
                        <span className="truncate">
                          <strong className="text-ink">Next:</strong> {attn.nextAction}
                        </span>
                      </div>
                    )}
                  </button>
                );
              })
            )}
          </div>
        </section>

        {/* Right Detail Panel */}
        <section
          data-testid="tower-right-pane"
          className="control-card flex min-h-[540px] flex-col overflow-hidden lg:col-span-7 lg:h-full lg:min-h-0 xl:col-span-8"
        >
          {!selectedId || (!detail && !loadingDetail) ? (
            <div className="flex flex-1 flex-col items-center justify-center p-8 text-center">
              <div className="text-sm font-medium text-ink">Select an NDR case</div>
              <p className="mt-1 max-w-sm text-pretty text-xs text-ink-subtle">
                Inspect WhatsApp messages, merged TMS timeline events, idempotency outbox keys, or trigger human takeover and voice fallback.
              </p>
            </div>
          ) : loadingDetail && !detail ? (
            <div className="flex flex-1 items-center justify-center p-8 text-xs text-ink-subtle">
              Loading shipment detail...
            </div>
          ) : detail ? (
            <>
              {/* Detail header */}
              <div className="shrink-0 border-b border-border p-3.5">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-sm font-bold text-ink">{detail.awb}</span>
                      <AttemptBadge attemptNo={detail.attempt_no} />
                      <StatusBadge status={detail.status} takenOver={detail.taken_over} />
                      <ReasonBadge reason={detail.reason_code} />
                      <LanguageBadge language={detail.language} />
                    </div>
                    <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-muted">
                      <span>
                        <strong className="font-medium text-ink" data-testid="detail-customer-name">
                          {detail.customer_name}
                        </strong>{" "}
                        <span className="font-mono text-[11px]" data-testid="detail-customer-phone">
                          ({detail.customer_phone})
                        </span>
                      </span>
                      <span className="text-border-strong">|</span>
                      <span>{detail.brand}</span>
                      <span className="text-border-strong">|</span>
                      <span className="font-mono text-[11px]">
                        {detail.payment_mode} {formatINRWhole(detail.cod_amount)}
                      </span>
                      <span className="text-border-strong">|</span>
                      <span className="font-mono text-[11px]">
                        {detail.city} {detail.pincode || ""}
                      </span>
                    </div>
                    {detail.courier_remark && (
                      <div className="mt-1 text-[11px] text-ink-subtle">
                        Courier remark: <span className="text-ink-muted">{detail.courier_remark}</span>
                      </div>
                    )}
                  </div>

                  {/* Quick ops controls */}
                  <div className="relative flex flex-wrap items-center gap-1.5">
                    {loadingDetail && detail && (
                      <span className="inline-flex items-center gap-1 rounded-full bg-surface-subtle px-2 py-1 text-[10px] font-medium text-ink-subtle">
                        <ArrowClockwise size={11} className="animate-spin" />
                        Updating...
                      </span>
                    )}

                    <button
                      type="button"
                      onClick={() => {
                        if (unmaskPII) {
                          setUnmaskPII(false);
                          setShowUnmaskPopover(false);
                          setUnmaskError(null);
                        } else {
                          setShowUnmaskPopover((v) => !v);
                          setUnmaskError(null);
                        }
                      }}
                      className="control-btn"
                      data-testid="pii-toggle"
                    >
                      {unmaskPII ? <EyeSlash size={13} /> : <Eye size={13} />}
                      {unmaskPII ? "Mask PII" : "Unmask PII"}
                    </button>

                    {showUnmaskPopover && !unmaskPII && (
                      <div
                        data-testid="pii-unmask-popover"
                        className="absolute right-0 top-9 z-30 w-72 rounded-card border border-border bg-surface p-3 shadow-lg"
                      >
                        <div className="mb-2 flex items-center justify-between">
                          <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-ink">
                            <LockSimple size={13} weight="bold" className="text-accent" />
                            Admin Authorization
                          </span>
                          <button
                            type="button"
                            onClick={() => setShowUnmaskPopover(false)}
                            className="rounded p-0.5 text-ink-subtle hover:bg-surface-subtle hover:text-ink"
                            aria-label="Close unmask dialog"
                          >
                            <X size={13} />
                          </button>
                        </div>
                        <p className="mb-2 text-[11px] leading-relaxed text-ink-muted">
                          Enter <span className="font-mono text-ink">OPS_ADMIN_TOKEN</span> to reveal unmasked PII. Every reveal is recorded in the audit log.
                        </p>
                        <form
                          onSubmit={(e) => {
                            e.preventDefault();
                            if (!detail) return;
                            if (!unmaskToken.trim()) {
                              setUnmaskError("Admin token required to unmask PII");
                              return;
                            }
                            void (async () => {
                              const ok = await loadDetail(detail.id, true, unmaskToken.trim(), unmaskReason.trim());
                              if (ok) {
                                setUnmaskPII(true);
                                setShowUnmaskPopover(false);
                                setUnmaskError(null);
                                pushToast("info", "PII unmasked and audit logged.");
                              }
                            })();
                          }}
                          className="space-y-2"
                        >
                          <input
                            type="password"
                            autoComplete="off"
                            value={unmaskToken}
                            onChange={(e) => setUnmaskToken(e.target.value)}
                            placeholder="OPS_ADMIN_TOKEN"
                            data-testid="pii-admin-token-input"
                            className="control-input w-full font-mono text-[11px]"
                          />
                          <input
                            type="text"
                            value={unmaskReason}
                            onChange={(e) => setUnmaskReason(e.target.value)}
                            placeholder="Reason (optional)"
                            data-testid="pii-reason-input"
                            className="control-input w-full text-[11px]"
                          />
                          {unmaskError && (
                            <div
                              data-testid="pii-unmask-error"
                              className="rounded border border-sla-red-border bg-sla-red-bg px-2 py-1 text-[11px] font-medium text-sla-red"
                            >
                              {unmaskError}
                            </div>
                          )}
                          <div className="flex items-center justify-end gap-1.5 pt-0.5">
                            <button
                              type="button"
                              onClick={() => setShowUnmaskPopover(false)}
                              className="control-btn py-1 text-[11px]"
                            >
                              Cancel
                            </button>
                            <button
                              type="submit"
                              data-testid="pii-unmask-submit"
                              className="control-btn-primary py-1 text-[11px]"
                            >
                              Reveal PII
                            </button>
                          </div>
                        </form>
                      </div>
                    )}

                    <Link
                      href={`/chat/?id=${encodeURIComponent(detail.id)}`}
                      className="control-btn"
                      data-testid="open-in-chat-link"
                    >
                      <ChatCircleText size={13} />
                      Open in Chat Simulator
                    </Link>

                    <button
                      type="button"
                      onClick={() => void handleTakeover()}
                      data-testid="takeover-button"
                      className={
                        detail.taken_over
                          ? "control-btn border-accent-border bg-accent-soft text-accent-text"
                          : "control-btn"
                      }
                    >
                      <UserSwitch size={13} weight="bold" />
                      {detail.taken_over ? "Resume Bot" : "Human Takeover"}
                    </button>

                    <button type="button" onClick={() => void handleTriggerReminder()} className="control-btn">
                      <BellRinging size={13} />
                      Trigger Reminder
                    </button>

                    <button
                      type="button"
                      onClick={() => setVoiceModalOpen(true)}
                      data-testid="launch-voice-button"
                      className="control-btn-primary"
                    >
                      <PhoneCall size={13} weight="bold" />
                      Launch Voice Call
                    </button>
                  </div>
                </div>

                {/* Tabs */}
                <div className="mt-3 flex items-center gap-1 border-t border-border pt-2.5">
                  {[
                    { id: "conversation", label: `Conversation (${detail.messages.length})` },
                    { id: "timeline", label: `Timeline (${detail.timeline.length})` },
                    { id: "outbox", label: `Idempotency Outbox (${detail.tms_actions.length})` },
                  ].map((tab) => (
                    <button
                      key={tab.id}
                      type="button"
                      onClick={() => setActiveTab(tab.id as DetailTab)}
                      className={`rounded-control px-3 py-1.5 text-xs font-medium transition-colors ${
                        activeTab === tab.id
                          ? "bg-accent-soft text-accent-text border border-accent-border"
                          : "border border-transparent text-ink-muted hover:bg-surface-subtle"
                      }`}
                    >
                      {tab.label}
                    </button>
                  ))}
                </div>
              </div>

              {/* Tab content */}
              <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-hidden p-3.5">
                {activeTab === "conversation" && (
                  <>
                    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
                      <WhatsAppThread
                        messages={detail.messages}
                        threadKey={detail.id}
                        compact
                      />
                    </div>

                    {!detail.taken_over && (
                      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 rounded-control border border-border bg-surface-subtle px-3 py-2 text-xs text-ink-muted">
                        <span className="inline-flex items-center gap-1.5">
                          <ShieldCheck size={14} weight="duotone" className="text-accent" />
                          <span>
                            <strong className="font-semibold text-ink">AI Monitoring Mode (read-only)</strong> - click Human Takeover to reply as Ops.
                          </span>
                        </span>
                        <Link
                          href={`/chat/?id=${encodeURIComponent(detail.id)}`}
                          className="font-medium text-accent hover:underline"
                        >
                          Simulate customer turn
                        </Link>
                      </div>
                    )}

                    {detail.taken_over && (
                      <div
                        data-testid="operator-panel"
                        className="shrink-0 rounded-card border border-accent-border bg-accent-soft/40 p-3"
                      >
                        <div className="mb-2 flex items-center justify-between text-xs font-semibold text-accent-text">
                          <span className="inline-flex items-center gap-1.5">
                            <UserSwitch size={14} weight="bold" />
                            Human Takeover Active (AI Bot Paused)
                          </span>
                          <span className="font-mono text-[10px] text-ink-subtle">
                            Operator: {detail.taken_over_by || "Ops Lead"}
                          </span>
                        </div>

                        <form onSubmit={(e) => void handleOperatorReply(e)} className="flex gap-2">
                          <input
                            type="text"
                            value={opReply}
                            onChange={(e) => setOpReply(e.target.value)}
                            placeholder="Write manual WhatsApp reply as Ops Lead..."
                            data-testid="operator-reply-input"
                            className="control-input flex-1"
                          />
                          <button
                            type="submit"
                            disabled={sendingOp || !opReply.trim()}
                            data-testid="operator-reply-send"
                            className="control-btn-primary shrink-0"
                          >
                            <PaperPlaneRight size={13} weight="bold" />
                            Send Reply
                          </button>
                        </form>

                        {/* Manual TMS action controls */}
                        <div className="mt-3 border-t border-accent-border/60 pt-2.5">
                          <div className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                            Manual TMS Write-Back
                          </div>
                          <div className="grid grid-cols-1 gap-2 sm:grid-cols-12">
                            <select
                              value={manualActionType}
                              onChange={(e) => setManualActionType(e.target.value)}
                              className="control-select sm:col-span-3"
                            >
                              <option value="reattempt">Reattempt</option>
                              <option value="address_update">Address Update</option>
                              <option value="prepaid">Prepaid Switch</option>
                              <option value="rto">RTO Confirm</option>
                              <option value="opt_out">Opt Out</option>
                            </select>

                            {manualActionType === "reattempt" && (
                              <>
                                <input
                                  type="date"
                                  value={manualDate}
                                  onChange={(e) => setManualDate(e.target.value)}
                                  className="control-input sm:col-span-3"
                                />
                                <select
                                  value={manualSlot}
                                  onChange={(e) => setManualSlot(e.target.value)}
                                  className="control-select sm:col-span-3"
                                >
                                  <option value="morning">Morning (9 AM to 12 PM)</option>
                                  <option value="afternoon">Afternoon (12 PM to 4 PM)</option>
                                  <option value="evening">Evening (4 PM to 8 PM)</option>
                                </select>
                              </>
                            )}

                            {manualActionType === "address_update" && (
                              <>
                                <input
                                  type="text"
                                  value={manualLine1}
                                  onChange={(e) => setManualLine1(e.target.value)}
                                  placeholder={unmaskPII ? "Line 1" : "Enter unmasked line 1"}
                                  className="control-input sm:col-span-3"
                                />
                                <input
                                  type="text"
                                  value={manualLandmark}
                                  onChange={(e) => setManualLandmark(e.target.value)}
                                  placeholder="Landmark"
                                  className="control-input sm:col-span-2"
                                />
                                <input
                                  type="text"
                                  value={manualPincode}
                                  onChange={(e) => setManualPincode(e.target.value)}
                                  placeholder="6-digit PIN"
                                  className="control-input font-mono sm:col-span-2"
                                />
                              </>
                            )}

                            {manualActionType === "rto" && (
                              <input
                                type="text"
                                value={manualRtoReason}
                                onChange={(e) => setManualRtoReason(e.target.value)}
                                placeholder="RTO reason"
                                className="control-input sm:col-span-6"
                              />
                            )}

                            {(manualActionType === "prepaid" || manualActionType === "opt_out") && (
                              <div className="flex items-center text-[11px] text-ink-muted sm:col-span-6">
                                {manualActionType === "prepaid"
                                  ? "Calls POST /v1/shipments/{awb}/payment-mode idempotently."
                                  : "Marks customer opted out and blocks future outreach."}
                              </div>
                            )}

                            <button
                              type="button"
                              disabled={submittingAction}
                              onClick={() => void handleManualAction()}
                              className="control-btn-primary sm:col-span-2 sm:col-start-11"
                            >
                              Apply
                            </button>
                          </div>
                        </div>
                      </div>
                    )}
                  </>
                )}

                {activeTab === "timeline" && (
                  <div className="ops-scroll min-h-0 flex-1 overflow-y-auto rounded-control border border-border bg-canvas p-3 pb-6">
                    {detail.timeline.length === 0 ? (
                      <div className="py-8 text-center text-xs text-ink-subtle">No timeline events recorded.</div>
                    ) : (
                      <ol className="divide-y divide-border">
                        {detail.timeline.map((ev, idx) => (
                          <li key={ev.id ?? idx} className="flex flex-col gap-1 py-2.5 text-xs">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex items-center gap-2">
                                <span
                                  className={`rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase ${
                                    ev.source === "tms"
                                      ? "border-accent-border bg-accent-soft text-accent-text"
                                      : "border-border bg-surface text-ink-muted"
                                  }`}
                                >
                                  {ev.source}
                                </span>
                                <span className="font-mono text-[11px] font-medium text-ink">{ev.event_type}</span>
                              </div>
                              <span className="font-mono text-[10px] tabular-nums text-ink-subtle">
                                {formatIST(ev.timestamp)}
                              </span>
                            </div>
                            <p className="text-ink-muted">{ev.summary}</p>
                            {ev.details && Object.keys(ev.details).length > 0 && (
                              <div className="flex flex-wrap gap-1.5 pt-0.5 text-[10px] font-mono">
                                {Boolean(ev.details.actor) && (
                                  <span className="rounded border border-border bg-surface px-1.5 py-0.5 text-ink-muted">
                                    actor: {String(ev.details.actor)}
                                  </span>
                                )}
                                {Boolean(ev.details.validator_verdict) && (
                                  <span className="rounded border border-accent-border bg-accent-soft px-1.5 py-0.5 text-accent-text">
                                    verdict: {String(ev.details.validator_verdict)}
                                  </span>
                                )}
                                {Boolean(ev.details.stage) && (
                                  <span className="rounded border border-sla-amber-border bg-sla-amber-bg px-1.5 py-0.5 text-amber-900 dark:text-amber-200">
                                    stage: {String(ev.details.stage)}
                                  </span>
                                )}
                                {Boolean(ev.details.requested_date) && Boolean(ev.details.confirmed_date) && (
                                  <span className="rounded border border-sla-amber-border bg-sla-amber-bg px-1.5 py-0.5 text-amber-900 dark:text-amber-200">
                                    req {String(ev.details.requested_date)} &rarr; conf {String(ev.details.confirmed_date)}
                                  </span>
                                )}
                                {ev.details.attempts !== undefined && (
                                  <span className="rounded border border-border bg-surface px-1.5 py-0.5 text-ink-muted">
                                    attempts: {String(ev.details.attempts)}
                                  </span>
                                )}
                                {Boolean(ev.details.midnight_blast_radius_est) && (
                                  <span className="rounded border border-sla-red-border bg-sla-red-bg px-1.5 py-0.5 text-red-800 dark:text-red-200">
                                    blast radius: {String(ev.details.midnight_blast_radius_est)}
                                  </span>
                                )}
                              </div>
                            )}
                            {ev.details && Object.keys(ev.details).length > 0 && (
                              <pre className="overflow-x-auto rounded border border-border bg-surface p-2 font-mono text-[10px] text-ink-subtle">
                                {JSON.stringify(ev.details, null, 2)}
                              </pre>
                            )}
                          </li>
                        ))}
                      </ol>
                    )}
                    {detail.tms_sync_note && (
                      <div className="mt-2 flex items-center gap-1.5 text-[11px] text-ink-subtle">
                        <Clock size={12} />
                        {detail.tms_sync_note}
                      </div>
                    )}
                  </div>
                )}

                {activeTab === "outbox" && (
                  <div className="ops-scroll max-h-[480px] overflow-y-auto rounded-md border border-border bg-canvas p-3">
                    {detail.tms_actions.length === 0 ? (
                      <div className="py-8 text-center text-xs text-ink-subtle">
                        No TMS write-back mutations in outbox yet.
                      </div>
                    ) : (
                      <div className="flex flex-col gap-2.5">
                        {detail.tms_actions.map((act, idx) => (
                          <div key={act.id ?? idx} className="rounded-md border border-border bg-surface p-3 text-xs">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex items-center gap-2">
                                <Key size={13} className="text-ink-subtle" />
                                <span className="font-mono font-semibold text-ink">{act.action_type}</span>
                                <OutboxStatusBadge status={act.status} />
                              </div>
                              <span className="font-mono text-[10px] text-ink-subtle">
                                attempts: {act.attempts ?? 1} | {formatIST(act.updated_at || act.created_at)}
                              </span>
                            </div>
                            <div className="mt-1.5 break-all font-mono text-[10px] text-ink-subtle">
                              Idempotency-Key: {act.idempotency_key}
                            </div>
                            {act.last_error && (
                              <div className="mt-1.5 flex items-center gap-1 text-[11px] text-red-700 dark:text-red-300">
                                <Warning size={12} weight="bold" />
                                {act.last_error}
                              </div>
                            )}
                            <div className="mt-2 grid grid-cols-1 gap-2 md:grid-cols-2">
                              <div>
                                <div className="mb-1 text-[10px] font-semibold uppercase text-ink-subtle">Request</div>
                                <pre className="max-h-28 overflow-auto rounded border border-border bg-surface-subtle p-2 font-mono text-[10px] text-ink">
                                  {JSON.stringify(act.request_payload || {}, null, 2)}
                                </pre>
                              </div>
                              <div>
                                <div className="mb-1 text-[10px] font-semibold uppercase text-ink-subtle">Response</div>
                                <pre className="max-h-28 overflow-auto rounded border border-border bg-surface-subtle p-2 font-mono text-[10px] text-ink">
                                  {JSON.stringify(act.response_payload || {}, null, 2)}
                                </pre>
                              </div>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            </>
          ) : null}
        </section>
      </div>

      {/* Sync NDRs Modal */}
      {showSyncModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4"
          role="dialog"
          aria-modal="true"
        >
          <div className="w-full max-w-md rounded-lg border border-border bg-surface shadow-xl">
            <div className="flex items-center justify-between border-b border-border px-4 py-3">
              <h2 className="text-sm font-semibold text-ink">Sync NDRs from TMS</h2>
              <button
                type="button"
                onClick={() => setShowSyncModal(false)}
                className="inline-flex h-7 w-7 items-center justify-center rounded-md border border-border bg-surface text-ink hover:bg-surface-subtle"
                aria-label="Close sync modal"
              >
                <X size={14} />
              </button>
            </div>
            <div className="flex flex-col gap-3 p-4 text-xs">
              <p className="text-ink-muted">
                Pulls pending NDR events via paginated <code className="font-mono text-[11px]">GET /v1/ndr</code>. Leave the API key blank to use the server default <code className="font-mono text-[11px]">TMS_API_KEY</code>.
              </p>
              <label className="flex flex-col gap-1">
                <span className="font-medium text-ink">TMS API Key (optional override)</span>
                <input
                  type="password"
                  value={syncApiKey}
                  onChange={(e) => setSyncApiKey(e.target.value)}
                  placeholder="Optional tenant key (not stored in browser)"
                  className="control-input font-mono"
                />
              </label>
              <label className="flex flex-col gap-1">
                <span className="font-medium text-ink">Max records to sync</span>
                <input
                  type="number"
                  min={1}
                  max={200}
                  value={syncLimit}
                  onChange={(e) => setSyncLimit(Number(e.target.value) || 25)}
                  className="control-input font-mono"
                />
              </label>
            </div>
            <div className="flex items-center justify-end gap-2 border-t border-border bg-surface-subtle px-4 py-2.5">
              <button type="button" onClick={() => setShowSyncModal(false)} className="control-btn">
                Cancel
              </button>
              <button
                type="button"
                disabled={syncing}
                onClick={() => void handleSync()}
                className="control-btn-primary"
              >
                <CheckCircle size={13} weight="bold" />
                {syncing ? "Syncing..." : "Run Sync"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Voice Call Modal */}
      {detail && (
        <VoiceCallModal
          open={voiceModalOpen}
          onClose={() => setVoiceModalOpen(false)}
          conversationId={detail.id}
          awb={detail.awb}
          customerName={detail.customer_name}
          language={detail.language}
          codAmount={detail.cod_amount}
          onCallUpdated={() => void refreshAll()}
        />
      )}
    </div>
  );
}
