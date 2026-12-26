"use client";

import React, { useEffect, useRef } from "react";
import {
  ArrowSquareOut,
  Check,
  Copy,
  CreditCard,
  PhoneCall,
  Robot,
  User,
  UserSwitch,
} from "@phosphor-icons/react";
import type { MessageItem } from "@/lib/types";
import { extractPaymentLinks, formatIST } from "@/lib/format";
import { PincodePill } from "./Badges";
import { useToast } from "./Toast";

export function WhatsAppThread({
  messages,
  fallbackPaymentLink,
  emptyLabel = "No messages yet in this conversation.",
  compact = false,
  typing = false,
  threadKey,
}: {
  messages: MessageItem[];
  fallbackPaymentLink?: string | null;
  emptyLabel?: string;
  compact?: boolean;
  typing?: boolean;
  threadKey?: string | null;
}) {
  const { pushToast } = useToast();
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const raf = window.requestAnimationFrame(() => {
      if (bottomRef.current) {
        bottomRef.current.scrollIntoView({ behavior: "auto", block: "end" });
      } else {
        el.scrollTop = el.scrollHeight;
      }
    });
    return () => window.cancelAnimationFrame(raf);
  }, [threadKey, messages.length, typing]);

  const copyLink = async (url: string) => {
    try {
      await navigator.clipboard.writeText(url);
      pushToast("success", "Payment link copied.");
    } catch {
      pushToast("info", "Copy unavailable in this browser context.");
    }
  };

  if (!messages.length && !typing) {
    return (
      <div className="wa-canvas flex min-h-0 flex-1 flex-col items-center justify-center rounded-card border border-rule p-6 text-center text-xs text-ink-subtle">
        <p>{emptyLabel}</p>
      </div>
    );
  }

  return (
    <div
      ref={scrollRef}
      className={`wa-canvas ops-scroll flex min-h-0 flex-1 flex-col gap-2.5 overflow-y-auto rounded-card border border-rule ${
        compact ? "p-3 pb-8" : "p-4 pb-8"
      }`}
    >
      {messages.map((msg, idx) => {
        const role = (msg.role || "").toLowerCase();
        const isCustomer = role === "customer" || role === "user" || role === "voice_customer";
        const isOperator = role === "operator" || role === "human";
        const isSystem = role === "system";
        const isVoice = msg.channel === "voice" || role.startsWith("voice_");

        const metaPaymentLink =
          typeof msg.metadata?.payment_link === "string" ? msg.metadata.payment_link : null;
        const inlineLinks = extractPaymentLinks(msg.text || "");
        const paymentLinks = Array.from(
          new Set(
            [
              ...(metaPaymentLink ? [metaPaymentLink] : []),
              ...inlineLinks,
              ...(idx === messages.length - 1 &&
              !isCustomer &&
              fallbackPaymentLink &&
              !metaPaymentLink &&
              inlineLinks.length === 0
                ? [fallbackPaymentLink]
                : []),
            ].filter(Boolean)
          )
        );

        const pincodeChecked =
          typeof msg.metadata?.pincode_checked === "string" ? msg.metadata.pincode_checked : null;
        const pincodeStatus =
          typeof msg.metadata?.pincode_status === "string" ? msg.metadata.pincode_status : null;

        if (isSystem) {
          return (
            <div key={msg.id ?? idx} className="flex justify-center">
              <div className="max-w-[90%] rounded-control border border-rule bg-surface px-3 py-1 text-center text-[11px] text-ink-muted">
                {msg.text}
              </div>
            </div>
          );
        }

        const bubbleClasses = isCustomer
          ? "bg-wa-in border-rule text-ink"
          : isOperator
            ? "bg-accent-soft border-accent-border text-ink"
            : "bg-wa-bubble border-wa-bubble-border text-ink";

        return (
          <div key={msg.id ?? idx} className={`flex shrink-0 ${isCustomer ? "justify-start" : "justify-end"}`}>
            <div
              className={`max-w-[88%] rounded-card border px-3.5 py-2.5 text-[13px] leading-relaxed shadow-[0_1px_1px_rgba(0,0,0,0.04)] sm:max-w-[78%] ${bubbleClasses}`}
            >
              <div className="mb-1 flex items-center justify-between gap-3 text-[10px] font-medium text-ink-subtle">
                <span className="inline-flex items-center gap-1 uppercase tracking-wide">
                  {isVoice ? (
                    <PhoneCall size={11} weight="bold" />
                  ) : isCustomer ? (
                    <User size={11} weight="bold" />
                  ) : isOperator ? (
                    <UserSwitch size={11} weight="bold" className="text-accent-text" />
                  ) : (
                    <Robot size={11} weight="bold" className="text-good" />
                  )}
                  {isVoice
                    ? isCustomer
                      ? "Customer (Voice)"
                      : "Voice Agent"
                    : isCustomer
                      ? "Customer"
                      : isOperator
                        ? "Ops Operator"
                        : "Rescue Bot"}
                  {msg.metadata?.tier ? (
                    <span className="rounded bg-surface/80 px-1 py-0 font-mono text-[9px] text-ink-muted">
                      {String(msg.metadata.tier)}
                    </span>
                  ) : null}
                </span>
                {msg.created_at && (
                  <span className="font-mono text-[10px] tabular-nums">{formatIST(msg.created_at)}</span>
                )}
              </div>

              <div className="whitespace-pre-wrap break-words" dir="auto">
                {msg.text}
              </div>

              {(pincodeChecked || pincodeStatus) && (
                <div className="mt-2">
                  <PincodePill pincode={pincodeChecked} status={pincodeStatus} />
                </div>
              )}

              {paymentLinks.length > 0 && (
                <div className="mt-2.5 flex flex-col gap-2">
                  {paymentLinks.map((url) => (
                    <div
                      key={url}
                      data-testid="payment-link-card"
                      className="rounded-control border border-rule-strong bg-surface p-2.5 text-xs"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="inline-flex items-center gap-1.5 font-semibold text-good">
                          <CreditCard size={14} weight="bold" />
                          Prepaid Payment Link
                        </span>
                        <span className="rounded border border-rule bg-fill-3 px-1.5 py-0.5 font-mono text-[10px] font-medium text-ink-muted">
                          UPI / Card
                        </span>
                      </div>
                      <div className="mt-1.5 truncate font-mono text-[11px] text-ink-muted" title={url}>
                        {url}
                      </div>
                      <div className="mt-2 flex flex-wrap items-center gap-2">
                        <a
                          href={url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="control-btn-primary py-1 text-[11px]"
                        >
                          Pay Now
                          <ArrowSquareOut size={12} weight="bold" />
                        </a>
                        <button
                          type="button"
                          onClick={() => copyLink(url)}
                          className="control-btn py-1 text-[11px]"
                        >
                          <Copy size={12} />
                          Copy Link
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {!isCustomer && (
                <div className="mt-1 flex justify-end text-good">
                  <Check size={12} weight="bold" />
                </div>
              )}
            </div>
          </div>
        );
      })}

      {typing && (
        <div className="flex shrink-0 justify-end" data-testid="chat-typing-indicator">
          <div className="inline-flex items-center gap-2 rounded-card border border-wa-bubble-border bg-wa-bubble px-3.5 py-2 text-xs text-ink-muted">
            <Robot size={13} weight="bold" className="text-good" />
            <span>Rescue Bot is replying</span>
            <span className="inline-flex items-center gap-1">
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-good" />
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-good [animation-delay:150ms]" />
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-good [animation-delay:300ms]" />
            </span>
          </div>
        </div>
      )}

      <div ref={bottomRef} className="h-1 shrink-0" />
    </div>
  );
}
