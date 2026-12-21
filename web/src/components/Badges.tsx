"use client";

import React from "react";
import {
  CheckCircle,
  Clock,
  Prohibit,
  ShieldWarning,
  UserSwitch,
  Warning,
} from "@phosphor-icons/react";
import { LANGUAGE_SHORT, REASON_LABELS, STATUS_LABELS } from "@/lib/format";

export function StatusBadge({ status, takenOver }: { status: string; takenOver?: boolean }) {
  const s = (status || "OPEN").toUpperCase();
  if (takenOver) {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-accent-border bg-accent-soft px-1.5 py-0.5 text-[11px] font-medium text-accent-text">
        <UserSwitch size={12} weight="bold" />
        Human Takeover
      </span>
    );
  }
  const label = STATUS_LABELS[s] || s.replace(/_/g, " ");
  if (
    s === "RESOLVED" ||
    s === "RESCHEDULED" ||
    s === "REATTEMPT_SCHEDULED" ||
    s === "ADDRESS_UPDATED" ||
    s === "PREPAID_PENDING"
  ) {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-emerald-200 bg-emerald-50 px-1.5 py-0.5 text-[11px] font-medium text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300">
        <CheckCircle size={12} weight="bold" />
        {label}
      </span>
    );
  }
  if (s === "RTO_CONFIRMED" || s === "OPTED_OUT") {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-border-strong bg-surface-subtle px-1.5 py-0.5 text-[11px] font-medium text-ink-muted">
        <Prohibit size={12} weight="bold" />
        {label}
      </span>
    );
  }
  if (s === "NEEDS_OPS" || s === "ESCALATED") {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-sla-red-border bg-sla-red-bg px-1.5 py-0.5 text-[11px] font-medium text-red-700 dark:text-red-300">
        <ShieldWarning size={12} weight="bold" />
        {label}
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded border border-border bg-surface-subtle px-1.5 py-0.5 text-[11px] font-medium text-ink-muted">
      <Clock size={12} />
      {label}
    </span>
  );
}

export function AttemptBadge({ attemptNo }: { attemptNo: number }) {
  if (attemptNo >= 2) {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-sla-red-border bg-sla-red-bg px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-wide text-red-700 dark:text-red-300">
        <Warning size={11} weight="bold" />
        A{attemptNo} URGENT
      </span>
    );
  }
  return (
    <span className="inline-flex items-center rounded border border-border bg-surface-subtle px-1.5 py-0.5 font-mono text-[10px] font-medium text-ink-subtle">
      A{attemptNo}
    </span>
  );
}

export function ReasonBadge({ reason }: { reason: string }) {
  const label = REASON_LABELS[reason] || reason.replace(/_/g, " ");
  return (
    <span className="inline-flex items-center rounded border border-border bg-surface px-1.5 py-0.5 text-[11px] font-medium text-ink-muted">
      {label}
    </span>
  );
}

export function LanguageBadge({ language }: { language: string }) {
  const code = (language || "en").toLowerCase();
  const label = LANGUAGE_SHORT[code] || code.toUpperCase();
  return (
    <span className="inline-flex items-center rounded border border-border bg-surface-subtle px-1.5 py-0.5 font-mono text-[10px] font-medium text-ink-muted">
      {label}
    </span>
  );
}

export function PincodePill({ status, pincode }: { status?: string | null; pincode?: string | null }) {
  if (!status && !pincode) return null;
  const st = (status || "").toLowerCase();
  if (st === "valid" || st === "serviceable" || st === "verified") {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-emerald-200 bg-emerald-50 px-2 py-0.5 font-mono text-[11px] font-medium text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300">
        <CheckCircle size={12} weight="bold" />
        PIN {pincode || ""} Verified
      </span>
    );
  }
  if (st === "unserviceable" || st === "malformed" || st === "invalid" || st === "rejected") {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-sla-red-border bg-sla-red-bg px-2 py-0.5 font-mono text-[11px] font-medium text-red-700 dark:text-red-300">
        <Warning size={12} weight="bold" />
        PIN {pincode || ""} {st === "malformed" ? "Invalid (6 digits req.)" : "Rejected"}
      </span>
    );
  }
  if (st === "pending") {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-sla-amber-border bg-sla-amber-bg px-2 py-0.5 font-mono text-[11px] font-medium text-amber-800 dark:text-amber-300">
        <Clock size={12} weight="bold" />
        PIN {pincode || ""} Pending
      </span>
    );
  }
  return (
    <span className="inline-flex items-center rounded border border-border bg-surface-subtle px-2 py-0.5 font-mono text-[11px] text-ink-muted">
      PIN {pincode}
    </span>
  );
}

export function OutboxStatusBadge({ status }: { status: string }) {
  const s = (status || "PENDING").toUpperCase();
  if (s === "CONFIRMED" || s === "RECONCILED") {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-emerald-200 bg-emerald-50 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300">
        <CheckCircle size={11} weight="bold" />
        {s}
      </span>
    );
  }
  if (s === "DEMO_SIMULATED") {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-accent-border bg-accent-soft px-1.5 py-0.5 font-mono text-[10px] font-semibold text-accent-text">
        <CheckCircle size={11} weight="bold" />
        DEMO SIMULATED
      </span>
    );
  }
  if (s === "FAILED") {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-sla-red-border bg-sla-red-bg px-1.5 py-0.5 font-mono text-[10px] font-semibold text-red-700 dark:text-red-300">
        <Warning size={11} weight="bold" />
        {s}
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded border border-sla-amber-border bg-sla-amber-bg px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-800 dark:text-amber-300">
      <Clock size={11} weight="bold" />
      {s}
    </span>
  );
}
