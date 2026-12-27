"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowCounterClockwise,
  CheckCircle,
  Microphone,
  MicrophoneSlash,
  PaperPlaneRight,
  Pause,
  PhoneCall,
  PhoneDisconnect,
  Play,
  WarningCircle,
  X,
} from "@phosphor-icons/react";
import { api } from "@/lib/api";
import { formatINRWhole, getNextValidISTDateInfo, LANGUAGE_LABELS } from "@/lib/format";
import { useToast } from "./Toast";

interface TranscriptEntry {
  speaker: string;
  text: string;
  dtmf?: string | null;
  timestamp?: string;
}

interface SpeechRecognitionInstance {
  lang: string;
  interimResults: boolean;
  maxAlternatives: number;
  start: () => void;
  stop: () => void;
  onresult: ((event: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
  onerror: (() => void) | null;
  onend: (() => void) | null;
}

const SPEECH_LANG_MAP: Record<string, string> = {
  en: "en-IN",
  hinglish: "en-IN",
  hi: "hi-IN",
  ta: "ta-IN",
};

function parseActionFields(action: Record<string, unknown> | string | null): Array<{ label: string; value: string }> {
  if (!action) return [];
  if (typeof action === "string") {
    try {
      const parsed = JSON.parse(action) as unknown;
      if (parsed && typeof parsed === "object") {
        return parseActionFields(parsed as Record<string, unknown>);
      }
    } catch {
      return [{ label: "Action", value: action.replace(/_/g, " ") }];
    }
    return [{ label: "Action", value: action.replace(/_/g, " ") }];
  }
  const fields: Array<{ label: string; value: string }> = [];
  const labelMap: Record<string, string> = {
    action: "Action",
    action_type: "Action",
    type: "Action",
    status: "Status",
    date: "Date (IST)",
    iso_date: "Date (IST)",
    slot: "Slot",
    pincode: "Pincode",
    payment_link: "Payment Link",
    reason: "Reason",
    mode: "Mode",
  };
  for (const [key, val] of Object.entries(action)) {
    if (val === null || val === undefined || val === "") continue;
    const label = labelMap[key] || key.replace(/_/g, " ");
    const display = typeof val === "object" ? JSON.stringify(val) : String(val);
    fields.push({ label, value: display });
  }
  return fields;
}

export function VoiceCallModal({
  open,
  onClose,
  conversationId,
  awb,
  customerName,
  language,
  codAmount,
  onCallUpdated,
}: {
  open: boolean;
  onClose: () => void;
  conversationId: string;
  awb: string;
  customerName: string;
  language: string;
  codAmount?: number;
  onCallUpdated?: () => void;
}) {
  const { pushToast } = useToast();
  const [callId, setCallId] = useState<string | null>(null);
  const [callState, setCallState] = useState<"idle" | "ringing" | "connected" | "ended" | "error">("idle");
  const [callLang, setCallLang] = useState(language || "en");
  const [transcript, setTranscript] = useState<TranscriptEntry[]>([]);
  const [spokenScript, setSpokenScript] = useState<string>("");
  const [nextDateLabel, setNextDateLabel] = useState<string>("");
  const [nextIsoDate, setNextIsoDate] = useState<string>("");
  const [tmsAction, setTmsAction] = useState<Record<string, unknown> | string | null>(null);
  const [outcome, setOutcome] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [isPlaying, setIsPlaying] = useState(false);
  const [audioStatus, setAudioStatus] = useState<"idle" | "loading" | "ready" | "speaking">("idle");
  const [audioSourceLabel, setAudioSourceLabel] = useState<"server" | "browser" | "unavailable">("server");
  const [activeAudioUrl, setActiveAudioUrl] = useState<string>("");
  const [inputText, setInputText] = useState("");
  const [sending, setSending] = useState(false);
  const [listening, setListening] = useState(false);
  const recognitionRef = useRef<SpeechRecognitionInstance | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const blobUrlRef = useRef<string | null>(null);
  const ttsAbortRef = useRef<AbortController | null>(null);
  const startedRef = useRef(false);

  const serverAudioUrl = useMemo(() => {
    if (!conversationId) return "";
    return `/api/voice/audio/${encodeURIComponent(conversationId)}?language=${encodeURIComponent(callLang)}`;
  }, [conversationId, callLang]);

  const effectiveAudioSrc = activeAudioUrl || serverAudioUrl;

  const fallbackDateInfo = useMemo(() => getNextValidISTDateInfo(), []);
  const rawDateLabel = nextDateLabel || fallbackDateInfo.label;
  const effectiveDateLabel = rawDateLabel ? rawDateLabel.charAt(0).toUpperCase() + rawDateLabel.slice(1) : rawDateLabel;
  const effectiveIsoDate = nextIsoDate || fallbackDateInfo.isoDate;

  const dtmfKeys = useMemo(
    () => [
      { key: "1", label: `${effectiveDateLabel} AM`, desc: `Morning (${effectiveIsoDate})` },
      { key: "2", label: `${effectiveDateLabel} PM`, desc: `Evening (${effectiveIsoDate})` },
      { key: "3", label: "WhatsApp Link", desc: "Send link / callback" },
      { key: "0", label: "Human Ops", desc: "Escalate to agent" },
    ],
    [effectiveDateLabel, effectiveIsoDate]
  );

  useEffect(() => {
    setCallLang(language || "en");
  }, [language]);

  const stopAllAudio = useCallback(() => {
    if (ttsAbortRef.current) {
      ttsAbortRef.current.abort();
      ttsAbortRef.current = null;
    }
    const audio = audioRef.current;
    if (audio) {
      try {
        audio.pause();
        audio.currentTime = 0;
      } catch {
        // Ignore media reset error
      }
    }
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch {
        // Ignore synthesis cancel error
      }
    }
    if (recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch {
        // Ignore
      }
      setListening(false);
    }
    setIsPlaying(false);
    setAudioStatus("idle");
  }, []);

  const playBrowserFallback = useCallback(
    (text: string, lang: string) => {
      if (!text || typeof window === "undefined" || !("speechSynthesis" in window)) {
        setAudioSourceLabel("unavailable");
        setAudioStatus("idle");
        setIsPlaying(false);
        return;
      }
      try {
        window.speechSynthesis.cancel();
        const utter = new SpeechSynthesisUtterance(text);
        utter.lang = SPEECH_LANG_MAP[lang] || "en-IN";
        utter.rate = 0.96;
        utter.onend = () => {
          setIsPlaying(false);
          setAudioStatus("idle");
        };
        utter.onerror = () => {
          setIsPlaying(false);
          setAudioStatus("idle");
        };
        setAudioSourceLabel("browser");
        setAudioStatus("speaking");
        setIsPlaying(true);
        window.speechSynthesis.speak(utter);
      } catch {
        setAudioSourceLabel("unavailable");
        setAudioStatus("idle");
        setIsPlaying(false);
      }
    },
    []
  );

  const playServerAudio = useCallback(
    async (restart = false, fallbackText?: string, fallbackLang?: string) => {
      // Never play both server <audio> and browser speechSynthesis simultaneously.
      if (typeof window !== "undefined" && "speechSynthesis" in window) {
        try {
          window.speechSynthesis.cancel();
        } catch {
          // Ignore
        }
      }
      const audio = audioRef.current;
      if (!audio || !effectiveAudioSrc) {
        if (fallbackText) playBrowserFallback(fallbackText, fallbackLang || callLang);
        return;
      }
      try {
        if (audio.getAttribute("src") !== effectiveAudioSrc) {
          audio.src = effectiveAudioSrc;
          audio.load();
        }
        if (restart) {
          audio.currentTime = 0;
        }
        setAudioSourceLabel("server");
        await audio.play();
        // State becomes "speaking" strictly via <audio onPlaying>.
      } catch (err) {
        const isNotAllowed =
          err instanceof DOMException && (err.name === "NotAllowedError" || err.name === "AbortError");
        if (isNotAllowed) {
          setIsPlaying(false);
          setAudioStatus("ready");
          return;
        }
        const textToSpeak = fallbackText || spokenScript;
        if (textToSpeak) {
          playBrowserFallback(textToSpeak, fallbackLang || callLang);
        } else {
          setAudioStatus("idle");
          setIsPlaying(false);
        }
      }
    },
    [callLang, effectiveAudioSrc, playBrowserFallback, spokenScript]
  );

  const playReplyViaTTS = useCallback(
    async (replyText: string, lang: string) => {
      const clean = (replyText || "").trim().slice(0, 500);
      if (!clean) return;
      stopAllAudio();
      const ctrl = new AbortController();
      ttsAbortRef.current = ctrl;
      setAudioSourceLabel("server");
      setAudioStatus("loading");
      try {
        const resp = await fetch("/api/voice/tts", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: clean, language: lang || "en" }),
          signal: ctrl.signal,
        });
        if (!resp.ok) {
          throw new Error(`TTS HTTP ${resp.status}`);
        }
        const blob = await resp.blob();
        if (ctrl.signal.aborted) return;
        const nextUrl = URL.createObjectURL(blob);
        const prevBlobUrl = blobUrlRef.current;
        blobUrlRef.current = nextUrl;
        setActiveAudioUrl(nextUrl);
        if (prevBlobUrl && prevBlobUrl !== nextUrl) {
          // Revoke the previous blob URL only after replacing it.
          window.setTimeout(() => URL.revokeObjectURL(prevBlobUrl), 250);
        }
        const audio = audioRef.current;
        if (audio) {
          audio.src = nextUrl;
          audio.load();
          try {
            await audio.play();
            // State becomes "speaking" strictly via <audio onPlaying>.
          } catch (playErr) {
            const isNotAllowed =
              playErr instanceof DOMException &&
              (playErr.name === "NotAllowedError" || playErr.name === "AbortError");
            setIsPlaying(false);
            setAudioStatus(isNotAllowed ? "ready" : "idle");
          }
        } else {
          setAudioStatus("ready");
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (ctrl.signal.aborted) return;
        playBrowserFallback(clean, lang);
      } finally {
        if (ttsAbortRef.current === ctrl) {
          ttsAbortRef.current = null;
        }
      }
    },
    [playBrowserFallback, stopAllAudio]
  );

  const togglePlayPause = useCallback(() => {
    if (isPlaying) {
      stopAllAudio();
      return;
    }
    void playServerAudio(false, spokenScript, callLang);
  }, [callLang, isPlaying, playServerAudio, spokenScript, stopAllAudio]);

  const handleReplay = useCallback(() => {
    stopAllAudio();
    void playServerAudio(true, spokenScript, callLang);
  }, [callLang, playServerAudio, spokenScript, stopAllAudio]);

  const initiateCall = useCallback(async () => {
    stopAllAudio();
    if (blobUrlRef.current) {
      URL.revokeObjectURL(blobUrlRef.current);
      blobUrlRef.current = null;
    }
    setActiveAudioUrl("");
    setCallState("ringing");
    setErrorMsg(null);
    setTmsAction(null);
    setOutcome(null);
    setTranscript([]);
    setSpokenScript("");
    setAudioSourceLabel("server");

    try {
      const res = await api.startVoiceCall(conversationId, callLang);
      const id = String(res.id || res.call_id || "");
      setCallId(id);

      if (res.next_date_label) setNextDateLabel(String(res.next_date_label));
      if (res.next_iso_date) setNextIsoDate(String(res.next_iso_date));

      const initialScript = String(
        res.spoken_script ||
          res.agent_text ||
          (Array.isArray(res.transcript) && res.transcript[0]?.text) ||
          "Namaste, this is Dellivery calling about your pending delivery."
      );
      setSpokenScript(initialScript);
      setTranscript(
        Array.isArray(res.transcript) && res.transcript.length > 0
          ? res.transcript
          : [{ speaker: "agent", text: initialScript }]
      );

      window.setTimeout(() => {
        setCallState((prev) => (prev === "ringing" ? "connected" : prev));
      }, 300);
    } catch (err) {
      setCallState("error");
      setErrorMsg(err instanceof Error ? err.message : "Failed to start voice call.");
    }
  }, [callLang, conversationId, stopAllAudio]);

  useEffect(() => {
    if (open && !startedRef.current) {
      startedRef.current = true;
      void initiateCall();
    }
    if (!open) {
      startedRef.current = false;
      stopAllAudio();
    }
  }, [open, initiateCall, stopAllAudio]);

  useEffect(() => {
    return () => {
      stopAllAudio();
      if (blobUrlRef.current) {
        URL.revokeObjectURL(blobUrlRef.current);
        blobUrlRef.current = null;
      }
    };
  }, [stopAllAudio]);

  // Stop audio if switching to a different conversation while modal stays mounted.
  useEffect(() => {
    stopAllAudio();
    setActiveAudioUrl("");
  }, [conversationId, stopAllAudio]);

  const sendTurn = async (payload: { dtmf?: string; text?: string }) => {
    if (!callId || sending || callState === "ended" || callState === "error") return;
    setSending(true);
    setErrorMsg(null);
    stopAllAudio();

    const localEntry: TranscriptEntry = payload.dtmf
      ? { speaker: "dtmf", text: `Pressed DTMF ${payload.dtmf}`, dtmf: payload.dtmf }
      : { speaker: "customer", text: payload.text || "" };
    setTranscript((prev) => [...prev, localEntry]);

    try {
      const res = await api.voiceTurn(callId, payload);
      const replyText = String(res.spoken_script || res.agent_text || "");
      if (Array.isArray(res.transcript) && res.transcript.length > 0) {
        setTranscript(res.transcript);
      } else if (replyText) {
        setTranscript((prev) => [...prev, { speaker: "agent", text: replyText }]);
      }
      if (replyText) {
        setSpokenScript(replyText);
        void playReplyViaTTS(replyText, String(res.language || callLang));
      }
      const isEnded = Boolean(res.ended || res.status === "COMPLETED" || res.status === "completed" || res.status === "ended");
      if (isEnded) {
        if (res.tms_action) {
          setTmsAction(res.tms_action as Record<string, unknown> | string);
          pushToast("success", "Voice turn synced to TMS.");
        }
        if (res.outcome) {
          setOutcome(String(res.outcome));
        }
        setCallState("ended");
      } else {
        setTmsAction(null);
        setOutcome(null);
      }
      setInputText("");
      onCallUpdated?.();
    } catch (err) {
      setTranscript((prev) => prev.filter((item) => item !== localEntry));
      setErrorMsg(err instanceof Error ? err.message : "Voice turn failed.");
    } finally {
      setSending(false);
    }
  };

  const toggleMic = () => {
    if (listening && recognitionRef.current) {
      recognitionRef.current.stop();
      setListening(false);
      return;
    }
    const win = window as unknown as {
      SpeechRecognition?: new () => SpeechRecognitionInstance;
      webkitSpeechRecognition?: new () => SpeechRecognitionInstance;
    };
    const SR = win.SpeechRecognition || win.webkitSpeechRecognition;
    if (!SR) {
      pushToast("info", "Browser speech recognition unavailable. Use DTMF or text input.");
      return;
    }
    try {
      const rec = new SR();
      rec.lang = SPEECH_LANG_MAP[callLang] || "en-IN";
      rec.interimResults = false;
      rec.maxAlternatives = 1;
      rec.onresult = (event) => {
        const transcriptText = event.results?.[0]?.[0]?.transcript || "";
        if (transcriptText) {
          setInputText(transcriptText);
        }
      };
      rec.onerror = () => setListening(false);
      rec.onend = () => setListening(false);
      recognitionRef.current = rec;
      setListening(true);
      rec.start();
    } catch {
      setListening(false);
      pushToast("info", "Could not start microphone. Type your reply or press DTMF.");
    }
  };

  const handleClose = () => {
    stopAllAudio();
    onCallUpdated?.();
    onClose();
  };

  const confirmationFields = useMemo(() => parseActionFields(tmsAction), [tmsAction]);
  const controlsDisabled = !callId || sending || callState === "error" || callState === "ended";

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4 backdrop-blur-[2px]"
      role="dialog"
      aria-modal="true"
      aria-labelledby="voice-modal-title"
      data-testid="voice-call-modal"
    >
      <div className="flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-card border border-rule bg-surface shadow-2xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-rule bg-fill-3 px-4 py-3">
          <div className="flex items-center gap-2.5">
            <div
              className="flex h-8 w-8 items-center justify-center rounded-control"
              style={{ backgroundColor: "var(--accent)", color: "var(--on-accent)" }}
            >
              <PhoneCall size={16} weight="bold" />
            </div>
            <div>
              <h2 id="voice-modal-title" className="text-sm font-semibold text-ink">
                Outbound Voice Simulator (TwiML Adapter)
              </h2>
              <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-ink-muted tabular-nums">
                <span>{awb}</span>
                <span className="text-rule-strong">|</span>
                <span>{customerName}</span>
                {codAmount !== undefined && (
                  <>
                    <span className="text-rule-strong">|</span>
                    <span>COD {formatINRWhole(codAmount)}</span>
                  </>
                )}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <span
              data-testid="voice-call-status"
              className={`rounded-control border px-2 py-0.5 font-mono text-[10px] font-semibold uppercase ${
                callState === "connected"
                  ? "border-rule bg-wa-bubble text-good"
                  : callState === "ringing"
                    ? "border-sla-amber-border bg-sla-amber-bg text-warn"
                    : callState === "error"
                      ? "border-sla-red-border bg-sla-red-bg text-risk"
                      : "border-rule bg-surface text-ink-muted"
              }`}
            >
              {callState === "ringing"
                ? "Ringing"
                : callState === "connected"
                  ? "Connected"
                  : callState === "ended"
                    ? "Call Ended"
                    : callState === "error"
                      ? "Error"
                      : "Starting"}
            </span>
            <button
              type="button"
              onClick={handleClose}
              aria-label="Close voice modal"
              className="inline-flex h-7 w-7 items-center justify-center rounded-control border border-rule-strong bg-control text-ink hover:bg-fill-3"
            >
              <X size={14} />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="ops-scroll flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-4">
          {/* Single unified audio player (server TTS primary, browser fallback only on error) */}
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-control border border-rule bg-fill-3 px-3 py-2.5 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium text-ink-muted">Language:</span>
              <span className="rounded-control border border-rule bg-surface px-2 py-0.5 font-mono text-[11px] font-medium text-ink">
                {LANGUAGE_LABELS[callLang] || callLang}
              </span>
              <span className="font-mono text-[10px] text-ink-subtle" data-testid="voice-audio-status">
                {audioStatus === "loading"
                  ? "Loading audio..."
                  : audioStatus === "ready"
                    ? "Audio ready - click Play"
                    : audioStatus === "speaking" && isPlaying
                      ? "Speaking..."
                      : audioSourceLabel === "server"
                        ? "Server TTS audio"
                        : audioSourceLabel === "browser"
                          ? "Browser voice fallback"
                          : "Audio unavailable"}
              </span>
            </div>

            {conversationId && (
              <audio
                ref={audioRef}
                preload="metadata"
                data-testid="voice-server-audio"
                src={effectiveAudioSrc}
                onPlaying={() => {
                  setIsPlaying(true);
                  setAudioStatus("speaking");
                }}
                onPause={() => {
                  setIsPlaying(false);
                  setAudioStatus((prev) => (prev === "speaking" ? "ready" : prev));
                }}
                onEnded={() => {
                  setIsPlaying(false);
                  setAudioStatus("idle");
                }}
                onError={() => {
                  setIsPlaying(false);
                  setAudioStatus("idle");
                  if (spokenScript) {
                    setAudioSourceLabel("browser");
                  }
                }}
                className="hidden"
              />
            )}

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={togglePlayPause}
                disabled={!serverAudioUrl && !spokenScript}
                data-testid="voice-play-toggle"
                className="control-btn-primary py-1.5"
              >
                {isPlaying ? <Pause size={13} weight="fill" /> : <Play size={13} weight="fill" />}
                {isPlaying ? "Pause" : "Play"}
              </button>
              <button
                type="button"
                onClick={handleReplay}
                disabled={!serverAudioUrl && !spokenScript}
                data-testid="voice-replay-button"
                className="control-btn py-1.5"
              >
                <ArrowCounterClockwise size={13} />
                Replay
              </button>
            </div>
          </div>

          {errorMsg && (
            <div className="flex items-center gap-2 rounded-control border border-sla-red-border bg-sla-red-bg px-3 py-2 text-xs text-risk">
              <WarningCircle size={15} weight="bold" className="shrink-0" />
              <span>{errorMsg}</span>
            </div>
          )}

          {/* Live Transcript */}
          <div className="rounded-control border border-rule bg-paper p-3">
            <div className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
              Call Transcript
            </div>
            <div className="ops-scroll flex max-h-48 flex-col gap-2 overflow-y-auto text-xs">
              {transcript.length === 0 ? (
                <div className="py-4 text-center text-ink-subtle">Connecting simulated outbound line...</div>
              ) : (
                transcript.map((entry, idx) => (
                  <div
                    key={idx}
                    className={`rounded-control border px-2.5 py-1.5 ${
                      entry.speaker === "agent"
                        ? "border-accent-border bg-accent-soft text-ink"
                        : entry.speaker === "dtmf"
                          ? "border-sla-amber-border bg-sla-amber-bg font-mono text-[11px] text-warn"
                          : "border-rule bg-surface text-ink"
                    }`}
                  >
                    <span className="mr-2 font-mono text-[10px] font-semibold uppercase text-ink-subtle">
                      {entry.speaker === "agent" ? "IVR" : entry.speaker === "dtmf" ? "KEY" : "CALLER"}
                    </span>
                    <span dir="auto">{entry.text}</span>
                  </div>
                ))
              )}
            </div>
          </div>

          {/* DTMF Keypad */}
          <div>
            <div className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
              DTMF Keypad {callState === "ended" ? "(Call ended, press Redial to start again)" : ""}
            </div>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              {dtmfKeys.map((item) => (
                <button
                  key={item.key}
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() => void sendTurn({ dtmf: item.key })}
                  data-testid={`dtmf-${item.key}`}
                  className="flex flex-col items-start rounded-control border border-rule-strong bg-control px-3 py-2 text-left transition-colors hover:border-focus hover:bg-accent-soft disabled:cursor-not-allowed disabled:opacity-45"
                >
                  <span className="font-mono text-sm font-bold text-accent-text">{item.key}</span>
                  <span className="text-[11px] font-medium text-ink">{item.label}</span>
                  <span className="text-[10px] text-ink-subtle">{item.desc}</span>
                </button>
              ))}
            </div>
          </div>

          {/* Voice / text input */}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (inputText.trim()) {
                void sendTurn({ text: inputText.trim() });
              }
            }}
            className="flex items-center gap-2"
          >
            <button
              type="button"
              onClick={toggleMic}
              disabled={controlsDisabled}
              className={`inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-control border border-rule-strong bg-control text-ink hover:bg-fill-3 disabled:opacity-45 ${
                listening ? "border-risk bg-sla-red-bg text-risk" : ""
              }`}
              title={listening ? "Stop microphone" : "Speak reply"}
              aria-label="Toggle microphone input"
            >
              {listening ? <MicrophoneSlash size={16} weight="bold" /> : <Microphone size={16} />}
            </button>
            <input
              type="text"
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              placeholder="Or type spoken response (English, Hinglish, Hindi, Tamil)..."
              disabled={controlsDisabled}
              className="control-input h-9 flex-1 text-xs"
            />
            <button
              type="submit"
              disabled={controlsDisabled || !inputText.trim()}
              className="control-btn-primary h-9 shrink-0 px-3"
            >
              <PaperPlaneRight size={14} weight="bold" />
              Send
            </button>
          </form>

          {/* Structured TMS Write-Back Confirmation */}
          {(tmsAction || outcome) && (
            <div
              data-testid="voice-tms-confirmation"
              className="rounded-control border border-wa-bubble-border bg-wa-bubble p-3 text-xs text-ink"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 font-semibold text-good">
                  <CheckCircle size={15} weight="bold" />
                  Call Outcome Recorded
                </div>
                {outcome && (
                  <span className="rounded-control border border-rule bg-surface px-2 py-0.5 font-mono text-[10px] font-semibold uppercase text-good">
                    {outcome.replace(/_/g, " ")}
                  </span>
                )}
              </div>
              {confirmationFields.length > 0 && (
                <dl className="mt-2 grid grid-cols-1 gap-1.5 rounded-control border border-rule bg-surface p-2.5 sm:grid-cols-2">
                  {confirmationFields.map((field) => (
                    <div key={`${field.label}-${field.value}`} className="flex flex-col">
                      <dt className="text-[10px] font-semibold uppercase tracking-wide text-ink-subtle">
                        {field.label}
                      </dt>
                      <dd className="break-words font-mono text-[11px] font-medium text-ink">{field.value}</dd>
                    </div>
                  ))}
                </dl>
              )}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between border-t border-rule bg-fill-3 px-4 py-2.5">
          <span className="font-mono text-[10px] text-ink-subtle">
            Adapter: browser simulator (Exotel rate card ~₹0.80/min)
          </span>
          <div className="flex items-center gap-2">
            {callState === "ended" && (
              <button
                type="button"
                onClick={() => {
                  startedRef.current = true;
                  void initiateCall();
                }}
                className="control-btn"
              >
                Redial
              </button>
            )}
            <button
              type="button"
              onClick={handleClose}
              className="inline-flex items-center gap-1.5 rounded-control border border-sla-red-border bg-sla-red-bg px-3 py-1.5 text-xs font-medium text-risk hover:opacity-90"
            >
              <PhoneDisconnect size={14} weight="bold" />
              {callState === "ended" ? "Close" : "End Call"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
