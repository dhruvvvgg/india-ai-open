"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowClockwise,
  BellRinging,
  ChatCircleText,
  PaperPlaneRight,
  PhoneCall,
  Plus,
  Sparkle,
} from "@phosphor-icons/react";
import { api } from "@/lib/api";
import type { ConversationDetail, ConversationSummary } from "@/lib/types";
import {
  ALL_BRANDS,
  ALL_CITIES,
  ALL_LANGUAGES,
  ALL_REASONS,
  formatINRWhole,
  LANGUAGE_LABELS,
  REASON_LABELS,
} from "@/lib/format";
import { AttemptBadge, LanguageBadge, PincodePill, ReasonBadge, StatusBadge } from "@/components/Badges";
import { WhatsAppThread } from "@/components/WhatsAppThread";
import { VoiceCallModal } from "@/components/VoiceCallModal";
import { useToast } from "@/components/Toast";

function getQuickReplies(detail: ConversationDetail | null): string[] {
  if (!detail) return [];
  const lang = (detail.language || "en").toLowerCase();
  const reason = (detail.reason_code || "").toUpperCase();

  if (detail.pending_action) {
    if (lang === "hi") return ["हाँ, कन्फर्म करें", "नहीं, बदलना है", "STOP"];
    if (lang === "ta") return ["ஆம், உறுதி செய்கிறேன்", "வேண்டாம்", "STOP"];
    if (lang === "hinglish") return ["Haan confirm karo", "Nahi change karo", "STOP"];
    return ["Yes, confirm", "No, change it", "STOP"];
  }

  if (reason === "ADDRESS_ISSUE") {
    return [
      "Flat 12B, MG Road, near Metro Station, 41102",
      "Flat 12B, MG Road, near Metro Station, 560034",
      "Yes, confirm",
      "STOP",
    ];
  }
  if (reason === "COD_NOT_READY") {
    if (lang === "hi") return ["ऑनलाइन पेमेंट लिंक भेजें", "हाँ, कन्फर्म करें", "कल सुबह डिलीवर करें"];
    if (lang === "ta") return ["ஆன்லைன் பேமெண்ட் லிங்க் அனுப்புங்கள்", "நாளை காலை அனுப்புங்கள்"];
    if (lang === "hinglish") return ["Prepaid UPI link bhejo", "Haan confirm", "Kal subah bhejo"];
    return ["Send prepaid UPI link", "Yes, confirm", "Deliver tomorrow morning"];
  }
  if (reason === "CUSTOMER_REFUSED") {
    return ["I did not order this, cancel and RTO", "Please reattempt tomorrow evening", "Yes, confirm"];
  }
  if (lang === "hi") return ["कल सुबह डिलीवर करें", "परसों शाम", "STOP"];
  if (lang === "ta") return ["நாளை காலை அனுப்புங்கள்", "நாளை மாலை", "STOP"];
  if (lang === "hinglish") return ["Kal morning bhejo", "Parso evening", "Haan confirm", "STOP"];
  return ["Tomorrow morning please", "Day after tomorrow evening", "Yes, confirm", "STOP"];
}

export default function ChatSimulatorPage() {
  const { pushToast } = useToast();

  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [loadingList, setLoadingList] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const [inputText, setInputText] = useState("");
  const [sending, setSending] = useState(false);
  const [reminding, setReminding] = useState(false);
  const [spawning, setSpawning] = useState(false);
  const [voiceOpen, setVoiceOpen] = useState(false);

  // Spawn controls
  const [spawnReason, setSpawnReason] = useState<string>("COD_NOT_READY");
  const [spawnLanguage, setSpawnLanguage] = useState<string>("en");
  const [spawnBrand, setSpawnBrand] = useState<string>("The Souled Store");
  const [spawnCity, setSpawnCity] = useState<string>("Bengaluru");
  const [spawnAttempt, setSpawnAttempt] = useState<number>(2);

  const detailAbortRef = useRef<AbortController | null>(null);

  const loadList = useCallback(async () => {
    setLoadingList(true);
    try {
      let rows: ConversationSummary[] = [];
      try {
        rows = await api.listChatConversations();
      } catch {
        rows = await api.listConversations();
      }
      setConversations(rows);
      const urlId =
        typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("id") : null;
      setSelectedId((prev) => {
        if (prev && rows.some((r) => r.id === prev)) return prev;
        if (urlId && rows.some((r) => r.id === urlId)) return urlId;
        return rows[0]?.id ?? null;
      });
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Failed to load chat threads.");
    } finally {
      setLoadingList(false);
    }
  }, [pushToast]);

  const loadDetail = useCallback(
    async (id: string) => {
      detailAbortRef.current?.abort();
      const ctrl = new AbortController();
      detailAbortRef.current = ctrl;
      setLoadingDetail(true);
      try {
        const d = await api.getConversation(id, false, { signal: ctrl.signal });
        if (!ctrl.signal.aborted) {
          setDetail(d);
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (ctrl.signal.aborted) return;
        pushToast("error", err instanceof Error ? err.message : "Failed to load thread.");
      } finally {
        if (detailAbortRef.current === ctrl) {
          setLoadingDetail(false);
        }
      }
    },
    [pushToast]
  );

  useEffect(() => {
    void loadList();
    return () => {
      detailAbortRef.current?.abort();
    };
  }, [loadList]);

  useEffect(() => {
    if (selectedId) {
      void loadDetail(selectedId);
    } else {
      setDetail(null);
    }
  }, [selectedId, loadDetail]);

  const handleSpawn = async () => {
    setSpawning(true);
    try {
      const res = await api.spawnSandboxNdr({
        reason_code: spawnReason,
        language: spawnLanguage,
        brand: spawnBrand,
        city: spawnCity,
        attempt_no: spawnAttempt,
      });
      const id = String(res.conversation_id || "");
      pushToast(
        "success",
        res.is_demo
          ? `Spawned local demo NDR (${res.awb || id.slice(0, 8)}).`
          : `Spawned live sandbox NDR (${res.awb || id.slice(0, 8)}).`
      );
      await loadList();
      if (id) {
        setSelectedId(id);
        await loadDetail(id);
      }
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Failed to spawn sandbox NDR.");
    } finally {
      setSpawning(false);
    }
  };

  const handleSend = async (textOverride?: string) => {
    const text = (textOverride ?? inputText).trim();
    if (!selectedId || !text || sending) return;
    const prevDetail = detail;
    const tempId = `optimistic-${Date.now()}`;
    setSending(true);
    if (!textOverride) setInputText("");

    // Immediate optimistic user message bubble for live WhatsApp feel
    if (prevDetail && prevDetail.id === selectedId) {
      setDetail({
        ...prevDetail,
        messages: [
          ...prevDetail.messages,
          {
            id: tempId,
            role: "customer",
            text,
            channel: "whatsapp",
            created_at: new Date().toISOString(),
          },
        ],
      });
    }

    try {
      await api.sendChatMessage(selectedId, text);
      await loadDetail(selectedId);
    } catch (err) {
      if (prevDetail && prevDetail.id === selectedId) {
        setDetail(prevDetail);
      }
      pushToast("error", err instanceof Error ? err.message : "Failed to send message.");
    } finally {
      setSending(false);
    }
  };

  const handleReminder = async () => {
    if (!selectedId || reminding) return;
    setReminding(true);
    try {
      const res = await api.triggerChatReminder(selectedId);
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
      await loadDetail(selectedId);
      await loadList();
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Failed to trigger reminder.");
    } finally {
      setReminding(false);
    }
  };

  const quickReplies = useMemo(() => getQuickReplies(detail), [detail]);

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold tracking-tight text-ink">WhatsApp-Style Chat &amp; Voice Simulator</h1>
          <p className="text-xs text-ink-subtle">
            Test live multilingual conversations (English, Hinglish, Hindi Devanagari, Tamil script), pincode checks, prepaid links, and outbound voice calls.
          </p>
        </div>
        <button type="button" onClick={() => void loadList()} className="control-btn">
          <ArrowClockwise size={14} />
          Refresh Threads
        </button>
      </div>

      <div className="grid grid-cols-1 gap-3 lg:h-[calc(100dvh-148px)] lg:min-h-[580px] lg:grid-cols-12 lg:items-stretch">
        {/* Left Sidebar: Spawn + Thread picker */}
        <aside className="flex min-h-0 flex-col gap-3 lg:col-span-4 lg:h-full lg:overflow-hidden xl:col-span-3">
          {/* Spawn Fresh Sandbox NDR card */}
          <div className="control-card shrink-0 p-3">
            <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-ink">
              <Sparkle size={14} weight="bold" className="text-accent-text" />
              Spawn Fresh Sandbox NDR
            </div>

            <div className="grid grid-cols-2 gap-2 text-xs">
              <label className="col-span-2 flex flex-col gap-1">
                <span className="text-[10px] font-medium uppercase text-ink-subtle">Reason Code</span>
                <select
                  value={spawnReason}
                  onChange={(e) => setSpawnReason(e.target.value)}
                  aria-label="Spawn reason code"
                  className="control-select w-full"
                >
                  {ALL_REASONS.map((r) => (
                    <option key={r} value={r}>
                      {REASON_LABELS[r] || r}
                    </option>
                  ))}
                </select>
              </label>

              <label className="flex flex-col gap-1">
                <span className="text-[10px] font-medium uppercase text-ink-subtle">Language</span>
                <select
                  value={spawnLanguage}
                  onChange={(e) => setSpawnLanguage(e.target.value)}
                  aria-label="Spawn language"
                  className="control-select w-full"
                >
                  {ALL_LANGUAGES.map((l) => (
                    <option key={l} value={l}>
                      {LANGUAGE_LABELS[l] || l}
                    </option>
                  ))}
                </select>
              </label>

              <label className="flex flex-col gap-1">
                <span className="text-[10px] font-medium uppercase text-ink-subtle">Attempt</span>
                <select
                  value={spawnAttempt}
                  onChange={(e) => setSpawnAttempt(Number(e.target.value))}
                  aria-label="Spawn attempt number"
                  className="control-select w-full"
                >
                  <option value={1}>Attempt 1</option>
                  <option value={2}>Attempt 2</option>
                </select>
              </label>

              <label className="flex flex-col gap-1">
                <span className="text-[10px] font-medium uppercase text-ink-subtle">Brand</span>
                <select
                  value={spawnBrand}
                  onChange={(e) => setSpawnBrand(e.target.value)}
                  aria-label="Spawn brand"
                  className="control-select w-full"
                >
                  {ALL_BRANDS.filter((b) => b !== "default").map((b) => (
                    <option key={b} value={b}>
                      {b}
                    </option>
                  ))}
                </select>
              </label>

              <label className="flex flex-col gap-1">
                <span className="text-[10px] font-medium uppercase text-ink-subtle">City</span>
                <select
                  value={spawnCity}
                  onChange={(e) => setSpawnCity(e.target.value)}
                  aria-label="Spawn city"
                  className="control-select w-full"
                >
                  {ALL_CITIES.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            <p className="mt-2 text-pretty text-[10px] leading-relaxed text-ink-subtle" data-testid="spawn-scope-note">
              Reason code and language apply to both modes. Brand, city, and attempt selectors apply to local demo fallback only (live TMS <code className="font-mono">/v1/sandbox/ndr</code> assigns them).
            </p>

            <button
              type="button"
              onClick={() => void handleSpawn()}
              disabled={spawning}
              data-testid="spawn-ndr-button"
              className="control-btn-primary mt-2.5 w-full py-2"
            >
              <Plus size={14} weight="bold" />
              {spawning ? "Spawning NDR..." : "Spawn Fresh Sandbox NDR"}
            </button>
          </div>

          {/* Threads list */}
          <div className="control-card flex min-h-0 flex-1 flex-col overflow-hidden">
            <div className="shrink-0 border-b border-border px-3 py-2 text-[11px] font-semibold uppercase tracking-wider text-ink-subtle tabular-nums">
              Active Threads ({conversations.length})
            </div>
            <div className="ops-scroll min-h-0 flex-1 divide-y divide-border overflow-y-auto">
              {loadingList ? (
                <div className="p-4 text-center text-xs text-ink-subtle">Loading threads...</div>
              ) : conversations.length === 0 ? (
                <div className="p-4 text-center text-xs text-ink-subtle">
                  No conversations yet. Spawn a fresh sandbox NDR above to start.
                </div>
              ) : (
                conversations.map((item) => {
                  const selected = item.id === selectedId;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => setSelectedId(item.id)}
                      className={`w-full px-3 py-2.5 text-left transition-colors ${
                        selected
                          ? "border-l-2 border-l-accent bg-accent-soft/60"
                          : "border-l-2 border-l-transparent hover:bg-surface-subtle"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate font-mono text-xs font-semibold text-ink">{item.awb}</span>
                        <LanguageBadge language={item.language} />
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-1">
                        <StatusBadge status={item.status} takenOver={item.taken_over} />
                        <ReasonBadge reason={item.reason_code} />
                        {item.is_demo && (
                          <span className="rounded border border-sla-amber-border bg-sla-amber-bg px-1 py-0 font-mono text-[9px] font-semibold text-amber-800 dark:text-amber-300">
                            DEMO
                          </span>
                        )}
                      </div>
                    </button>
                  );
                })
              )}
            </div>
          </div>
        </aside>

        {/* Right WhatsApp chat stage */}
        <section
          data-testid="chat-right-pane"
          className="control-card flex min-h-[520px] flex-col overflow-hidden lg:col-span-8 lg:h-full lg:min-h-0 xl:col-span-9"
        >
          {!detail ? (
            <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center">
              <ChatCircleText size={32} className="text-ink-subtle" />
              <div className="text-sm font-medium text-ink">
                {loadingDetail ? "Loading conversation..." : "No conversation selected"}
              </div>
              <p className="max-w-sm text-pretty text-xs text-ink-subtle">
                Pick an existing NDR thread on the left or click &quot;Spawn Fresh Sandbox NDR&quot; to test a live rescue flow.
              </p>
            </div>
          ) : (
            <>
              {/* Chat Header */}
              <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-border bg-surface-subtle px-4 py-3">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-sm font-bold text-ink">{detail.awb}</span>
                    <AttemptBadge attemptNo={detail.attempt_no} />
                    <StatusBadge status={detail.status} takenOver={detail.taken_over} />
                    <LanguageBadge language={detail.language} />
                    {detail.is_demo && (
                      <span className="rounded border border-sla-amber-border bg-sla-amber-bg px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-800 dark:text-amber-300">
                        LOCAL DEMO
                      </span>
                    )}
                    {detail.pincode_status && (
                      <PincodePill status={detail.pincode_status} pincode={detail.pincode} />
                    )}
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-x-2 text-[11px] text-ink-muted">
                    <span>{detail.brand}</span>
                    <span>/</span>
                    <span>{detail.city}</span>
                    <span>/</span>
                    <span className="font-mono tabular-nums">{formatINRWhole(detail.cod_amount)} {detail.payment_mode}</span>
                    {detail.courier_remark && (
                      <>
                        <span>/</span>
                        <span>{detail.courier_remark}</span>
                      </>
                    )}
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => void handleReminder()}
                    disabled={reminding}
                    data-testid="simulate-reminder-button"
                    className="control-btn"
                  >
                    <BellRinging size={13} />
                    {reminding ? "Simulating..." : "Simulate No-Reply Reminder"}
                  </button>
                  <button
                    type="button"
                    onClick={() => setVoiceOpen(true)}
                    data-testid="outbound-voice-button"
                    className="control-btn-primary"
                  >
                    <PhoneCall size={13} weight="bold" />
                    Outbound Voice Call
                  </button>
                </div>
              </div>

              {/* Message thread */}
              <div className="flex min-h-0 flex-1 flex-col overflow-hidden p-3">
                <WhatsAppThread
                  messages={detail.messages}
                  threadKey={detail.id}
                  typing={sending && !detail.taken_over}
                />
              </div>

              {/* Quick replies + composer */}
              <div className="shrink-0 border-t border-border bg-surface-subtle p-3">
                {quickReplies.length > 0 && (
                  <div className="mb-2 flex flex-wrap items-center gap-1.5">
                    <span className="mr-1 text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                      Quick test replies:
                    </span>
                    {quickReplies.map((chip) => (
                      <button
                        key={chip}
                        type="button"
                        disabled={sending}
                        onClick={() => void handleSend(chip)}
                        className="rounded-full border border-border-strong bg-surface px-2.5 py-1 text-[11px] text-ink transition-colors hover:border-accent hover:bg-accent-soft"
                      >
                        {chip}
                      </button>
                    ))}
                  </div>
                )}

                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void handleSend();
                  }}
                  className="flex items-center gap-2"
                >
                  <input
                    type="text"
                    value={inputText}
                    onChange={(e) => setInputText(e.target.value)}
                    placeholder="Type customer message (English, Hinglish, हिन्दी, தமிழ்)..."
                    disabled={sending}
                    data-testid="chat-input"
                    className="control-input h-9 flex-1 text-xs"
                  />
                  <button
                    type="submit"
                    disabled={sending || !inputText.trim()}
                    data-testid="chat-send-button"
                    className="control-btn-primary h-9 px-4"
                  >
                    <PaperPlaneRight size={14} weight="bold" />
                    {sending ? "Sending..." : "Send"}
                  </button>
                </form>

                {detail.taken_over && (
                  <p className="mt-1.5 text-[11px] text-accent-text">
                    Note: Human takeover is active for this conversation. AI replies are paused until resumed in Control Tower.
                  </p>
                )}
              </div>
            </>
          )}
        </section>
      </div>

      {detail && (
        <VoiceCallModal
          open={voiceOpen}
          onClose={() => setVoiceOpen(false)}
          conversationId={detail.id}
          awb={detail.awb}
          customerName={detail.customer_name}
          language={detail.language}
          codAmount={detail.cod_amount}
          onCallUpdated={() => {
            void loadDetail(detail.id);
            void loadList();
          }}
        />
      )}
    </div>
  );
}
