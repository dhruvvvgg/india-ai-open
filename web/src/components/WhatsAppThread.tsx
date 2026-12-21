"use client";

import React from "react";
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
}: {
  messages: MessageItem[];
  fallbackPaymentLink?: string | null;
  emptyLabel?: string;
  compact?: boolean;
}) {
  const { pushToast } = useToast();

  const copyLink = async (url: string) => {
    try {
      await navigator.clipboard.writeText(url);
      pushToast("success", "Payment link copied.");
    } catch {
      pushToast("info", "Copy unavailable in this browser context.");
    }
  };

  if (!messages.length) {
    return (
      <div className="wa-canvas flex h-full min-h-[220px] flex-col items-center justify-center rounded-md border border-border p-6 text-center text-xs text-ink-subtle">
        <p>{emptyLabel}</p>
      </div>
    );
  }

  return (
    <div
      className={`wa-canvas ops-scroll flex flex-col gap-2.5 overflow-y-auto rounded-md border border-border ${
        compact ? "p-3" : "p-4"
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
              <div className="max-w-[90%] rounded-md border border-border bg-surface/90 px-3 py-1 text-center text-[11px] text-ink-muted shadow-sm">
                {msg.text}
              </div>
            </div>
          );
        }

        const bubbleClasses = isCustomer
          ? "bg-wa-in border-border text-ink"
          : isOperator
            ? "bg-accent-soft border-accent-border text-ink"
            : "bg-wa-bubble border-wa-bubble-border text-ink";

        return (
          <div key={msg.id ?? idx} className={`flex ${isCustomer ? "justify-start" : "justify-end"}`}>
            <div
              className={`max-w-[88%] rounded-lg border px-3 py-2 text-[13px] leading-relaxed shadow-[0_1px_1px_rgba(15,23,42,0.05)] sm:max-w-[78%] ${bubbleClasses}`}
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
                    <Robot size={11} weight="bold" className="text-wa-green" />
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
                    <span className="rounded bg-surface/70 px-1 py-0 font-mono text-[9px] text-ink-muted">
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
                      className="rounded-md border border-emerald-300 bg-surface p-2.5 text-xs dark:border-emerald-700"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="inline-flex items-center gap-1.5 font-semibold text-emerald-700 dark:text-emerald-300">
                          <CreditCard size={14} weight="bold" />
                          Prepaid Payment Link
                        </span>
                        <span className="rounded border border-emerald-200 bg-emerald-50 px-1.5 py-0.5 font-mono text-[10px] font-medium text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300">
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
                          className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-700"
                        >
                          Pay Now
                          <ArrowSquareOut size={12} weight="bold" />
                        </a>
                        <button
                          type="button"
                          onClick={() => copyLink(url)}
                          className="inline-flex items-center gap-1 rounded border border-border bg-surface-subtle px-2 py-1 text-[11px] font-medium text-ink hover:bg-border/50"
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
                <div className="mt-1 flex justify-end text-emerald-700 dark:text-emerald-400">
                  <Check size={12} weight="bold" />
                </div>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}
