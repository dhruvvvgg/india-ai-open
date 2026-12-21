"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  CheckCircle,
  Microphone,
  MicrophoneSlash,
  PaperPlaneRight,
  PhoneCall,
  PhoneDisconnect,
  SpeakerHigh,
  SpeakerSlash,
  WarningCircle,
  X,
} from "@phosphor-icons/react";
import { api } from "@/lib/api";
import { formatINRWhole, LANGUAGE_LABELS } from "@/lib/format";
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

const DTMF_KEYS = [
  { key: "1", label: "Tomorrow AM", desc: "Reattempt morning" },
  { key: "2", label: "Tomorrow PM", desc: "Reattempt evening" },
  { key: "3", label: "WhatsApp Link", desc: "Send link / callback" },
  { key: "0", label: "Human Ops", desc: "Escalate to agent" },
];

const SPEECH_LANG_MAP: Record<string, string> = {
  en: "en-IN",
  hinglish: "en-IN",
  hi: "hi-IN",
  ta: "ta-IN",
};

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
  const [tmsAction, setTmsAction] = useState<Record<string, unknown> | null>(null);
  const [outcome, setOutcome] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [ttsMuted, setTtsMuted] = useState(false);
  const [ttsSupported, setTtsSupported] = useState(false);
  const [inputText, setInputText] = useState("");
  const [sending, setSending] = useState(false);
  const [listening, setListening] = useState(false);
  const recognitionRef = useRef<SpeechRecognitionInstance | null>(null);
  const startedRef = useRef(false);

  useEffect(() => {
    setCallLang(language || "en");
  }, [language]);

  useEffect(() => {
    setTtsSupported(typeof window !== "undefined" && "speechSynthesis" in window);
  }, []);

  const speakText = useCallback(
    (text: string, lang: string) => {
      if (ttsMuted || !text || typeof window === "undefined" || !("speechSynthesis" in window)) {
        return;
      }
      try {
        window.speechSynthesis.cancel();
        const utter = new SpeechSynthesisUtterance(text);
        utter.lang = SPEECH_LANG_MAP[lang] || "en-IN";
        utter.rate = 0.96;
        window.speechSynthesis.speak(utter);
      } catch {
        // Graceful text fallback when synthesis is blocked or unsupported
      }
    },
    [ttsMuted]
  );

  const stopSpeech = useCallback(() => {
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch {
        // Ignore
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
  }, []);

  const initiateCall = useCallback(async () => {
    setCallState("ringing");
    setErrorMsg(null);
    setTmsAction(null);
    setOutcome(null);
    setTranscript([]);
    setSpokenScript("");

    try {
      const res = await api.startVoiceCall(conversationId, callLang);
      const id = String(res.id || res.call_id || "");
      setCallId(id);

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
        speakText(initialScript, res.language || callLang);
      }, 350);
    } catch (err) {
      setCallState("error");
      setErrorMsg(err instanceof Error ? err.message : "Failed to start voice call.");
    }
  }, [callLang, conversationId, speakText]);

  useEffect(() => {
    if (open && !startedRef.current) {
      startedRef.current = true;
      void initiateCall();
    }
    if (!open) {
      startedRef.current = false;
      stopSpeech();
    }
  }, [open, initiateCall, stopSpeech]);

  const sendTurn = async (payload: { dtmf?: string; text?: string }) => {
    if (!callId || sending) return;
    setSending(true);
    setErrorMsg(null);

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
        speakText(replyText, res.language || callLang);
      }
      if (res.tms_action) {
        setTmsAction(res.tms_action);
        pushToast("success", "Voice turn synced to TMS.");
      }
      if (res.outcome) {
        setOutcome(String(res.outcome));
      }
      if (res.ended || res.status === "completed" || res.status === "ended") {
        setCallState("ended");
      }
      setInputText("");
      onCallUpdated?.();
    } catch (err) {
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
    stopSpeech();
    onClose();
  };

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-labelledby="voice-modal-title"
      data-testid="voice-call-modal"
    >
      <div className="flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-lg border border-border bg-surface shadow-xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-border bg-surface-subtle px-4 py-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-md bg-accent text-white">
              <PhoneCall size={16} weight="bold" />
            </div>
            <div>
              <h2 id="voice-modal-title" className="text-sm font-semibold text-ink">
                Outbound Voice Call Simulator
              </h2>
              <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-ink-muted">
                <span>{awb}</span>
                <span className="text-border-strong">|</span>
                <span>{customerName}</span>
                {codAmount !== undefined && (
                  <>
                    <span className="text-border-strong">|</span>
                    <span>COD {formatINRWhole(codAmount)}</span>
                  </>
                )}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <span
              className={`rounded border px-2 py-0.5 font-mono text-[10px] font-semibold uppercase ${
                callState === "connected"
                  ? "border-emerald-300 bg-emerald-50 text-emerald-700 dark:border-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300"
                  : callState === "ringing"
                    ? "border-sla-amber-border bg-sla-amber-bg text-amber-800 dark:text-amber-300"
                    : callState === "error"
                      ? "border-sla-red-border bg-sla-red-bg text-red-700 dark:text-red-300"
                      : "border-border bg-surface text-ink-muted"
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
              className="inline-flex h-7 w-7 items-center justify-center rounded-md border border-border bg-surface text-ink hover:bg-surface-subtle"
            >
              <X size={14} />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="ops-scroll flex flex-1 flex-col gap-3 overflow-y-auto p-4">
          {/* Audio controls & language */}
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-surface-subtle px-3 py-2 text-xs">
            <div className="flex items-center gap-2">
              <span className="font-medium text-ink-muted">Script language:</span>
              <span className="rounded border border-border bg-surface px-2 py-0.5 font-mono text-[11px] font-medium text-ink">
                {LANGUAGE_LABELS[callLang] || callLang}
              </span>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => {
                  const next = !ttsMuted;
                  setTtsMuted(next);
                  if (next) stopSpeech();
                }}
                className="control-btn py-1"
              >
                {ttsMuted ? <SpeakerSlash size={13} /> : <SpeakerHigh size={13} />}
                {ttsMuted ? "Audio Muted" : ttsSupported ? "TTS On" : "Text Fallback"}
              </button>
              {spokenScript && (
                <button type="button" onClick={() => speakText(spokenScript, callLang)} className="control-btn py-1">
                  Replay Script
                </button>
              )}
            </div>
          </div>

          {errorMsg && (
            <div className="flex items-center gap-2 rounded-md border border-sla-red-border bg-sla-red-bg px-3 py-2 text-xs text-red-700 dark:text-red-300">
              <WarningCircle size={15} weight="bold" className="shrink-0" />
              <span>{errorMsg}</span>
            </div>
          )}

          {/* Live Transcript */}
          <div className="rounded-md border border-border bg-canvas p-3">
            <div className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
              Live Call Transcript
            </div>
            <div className="ops-scroll flex max-h-48 flex-col gap-2 overflow-y-auto text-xs">
              {transcript.length === 0 ? (
                <div className="py-4 text-center text-ink-subtle">Connecting simulated outbound line...</div>
              ) : (
                transcript.map((entry, idx) => (
                  <div
                    key={idx}
                    className={`rounded border px-2.5 py-1.5 ${
                      entry.speaker === "agent"
                        ? "border-accent-border bg-accent-soft text-ink"
                        : entry.speaker === "dtmf"
                          ? "border-sla-amber-border bg-sla-amber-bg font-mono text-[11px] text-amber-900 dark:text-amber-200"
                          : "border-border bg-surface text-ink"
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
              DTMF Keypad
            </div>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              {DTMF_KEYS.map((item) => (
                <button
                  key={item.key}
                  type="button"
                  disabled={!callId || sending || callState === "error"}
                  onClick={() => void sendTurn({ dtmf: item.key })}
                  data-testid={`dtmf-${item.key}`}
                  className="flex flex-col items-start rounded-md border border-border bg-surface px-3 py-2 text-left transition-colors hover:border-accent hover:bg-accent-soft disabled:opacity-50"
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
              className={`control-btn h-9 w-9 shrink-0 p-0 ${
                listening ? "border-red-400 bg-sla-red-bg text-red-700" : ""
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
              disabled={!callId || sending || callState === "error"}
              className="control-input h-9 flex-1 text-xs"
            />
            <button
              type="submit"
              disabled={!callId || sending || !inputText.trim()}
              className="control-btn-primary h-9 shrink-0 px-3"
            >
              <PaperPlaneRight size={14} weight="bold" />
              Send
            </button>
          </form>

          {/* TMS Write-Back Confirmation */}
          {(tmsAction || outcome) && (
            <div
              data-testid="voice-tms-confirmation"
              className="rounded-md border border-emerald-300 bg-emerald-50 p-3 text-xs text-emerald-900 dark:border-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-200"
            >
              <div className="flex items-center gap-1.5 font-semibold">
                <CheckCircle size={15} weight="bold" />
                Call Outcome Recorded {outcome ? `(${outcome})` : ""}
              </div>
              {tmsAction && (
                <pre className="mt-1.5 overflow-x-auto rounded border border-emerald-200 bg-surface/80 p-2 font-mono text-[10px] text-ink dark:border-emerald-800">
                  {JSON.stringify(tmsAction, null, 2)}
                </pre>
              )}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between border-t border-border bg-surface-subtle px-4 py-2.5">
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
              className="inline-flex items-center gap-1.5 rounded-md border border-red-300 bg-sla-red-bg px-3 py-1.5 text-xs font-medium text-red-700 hover:bg-red-100 dark:border-red-800 dark:text-red-300"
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
