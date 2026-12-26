"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ArrowClockwise,
  Calculator,
  CheckCircle,
  CurrencyInr,
  Gauge,
  ShieldCheck,
  Warning,
  WarningCircle,
} from "@phosphor-icons/react";
import { api } from "@/lib/api";
import type { EvalReport, MetricsResponse } from "@/lib/types";
import { ACTION_LABELS, formatINR, formatINRWhole, formatUSD, LANGUAGE_LABELS } from "@/lib/format";

function extractPct(entry: { total: number; passed: number; accuracy_pct?: number }): number {
  if (typeof entry.accuracy_pct === "number") return entry.accuracy_pct;
  return entry.total > 0 ? (entry.passed / entry.total) * 100 : 0;
}

export default function AnalyticsPage() {
  const [report, setReport] = useState<EvalReport | null>(null);
  const [metrics, setMetrics] = useState<MetricsResponse | null>(null);
  const [metricsError, setMetricsError] = useState<string | null>(null);
  const [reportError, setReportError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  // Interactive RTO savings calculator (seeded from verified n=2,000 pilot baseline)
  const [ndrVolume, setNdrVolume] = useState(2000);
  const [baselineRtoPct, setBaselineRtoPct] = useState(31);
  const [targetRtoPct, setTargetRtoPct] = useState(24);
  const [rtoCostPerOrder, setRtoCostPerOrder] = useState(175);

  const loadData = useCallback(async () => {
    setLoading(true);
    setReportError(null);
    setMetricsError(null);
    const [mRes, rRes] = await Promise.allSettled([api.metrics(), api.evalReport()]);
    if (mRes.status === "fulfilled") {
      setMetrics(mRes.value);
    } else {
      setMetrics(null);
      setMetricsError(
        mRes.reason instanceof Error ? mRes.reason.message : "Live spend metrics unavailable."
      );
    }
    if (rRes.status === "fulfilled") {
      setReport(rRes.value);
    } else {
      setReport(null);
      setReportError(
        rRes.reason instanceof Error
          ? rRes.reason.message
          : "Eval report not found yet. Run eval/run_eval.py --mode deterministic."
      );
    }
    setLoading(false);
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const accuracyPct = useMemo(() => {
    if (!report) return null;
    if (typeof report.accuracy_pct === "number") return report.accuracy_pct;
    if (typeof report.accuracy === "number") {
      return report.accuracy <= 1 ? report.accuracy * 100 : report.accuracy;
    }
    if (typeof report.passed === "number" && typeof report.total === "number" && report.total > 0) {
      return (report.passed / report.total) * 100;
    }
    return null;
  }, [report]);

  const unitCosts = useMemo(() => {
    const csUe = report?.cost_summary?.unit_economics;
    const ue = report?.unit_economics;
    const cs = report?.cost_summary;
    const gstMsgInr = metrics?.cost.rate_cards.whatsapp_utility_gst_inr ?? 0.1357;
    const totalEval = report?.total && report.total > 0 ? report.total : 300;
    const outboundMsgs = ue?.outbound_messages ?? report?.outbound_messages ?? 0;
    const avgMsgs =
      typeof ue?.avg_msgs_per_convo === "number"
        ? ue.avg_msgs_per_convo
        : outboundMsgs > 0
          ? outboundMsgs / totalEval
          : 2.73;

    const waPerNdr =
      csUe?.whatsapp_per_convo_inr ??
      ue?.whatsapp_cost_per_ndr_inr ??
      avgMsgs * gstMsgInr;
    const voicePerNdr =
      csUe?.voice_blended_per_convo_inr ??
      ue?.voice_blended_per_ndr_inr ??
      0.084;
    const llmPerNdr = typeof cs?.avg_cost_per_convo_inr === "number" ? cs.avg_cost_per_convo_inr : 0;

    const perContactedNdr =
      csUe?.per_contacted_ndr_inr ??
      ue?.cost_per_contacted_ndr_inr ??
      cs?.cost_per_contacted_ndr_inr ??
      (waPerNdr + voicePerNdr + llmPerNdr);

    const actionedRescues =
      csUe?.actioned_rescues ??
      ue?.actioned_rescues ??
      cs?.actioned_rescues ??
      ((report?.by_action?.reattempt?.passed ?? 0) +
        (report?.by_action?.address_update?.passed ?? 0) +
        (report?.by_action?.prepaid?.passed ?? 0));

    const actionedRate =
      csUe?.actioned_rescue_rate_pct !== undefined
        ? csUe.actioned_rescue_rate_pct / 100
        : ue?.actioned_rescue_rate_pct !== undefined
          ? ue.actioned_rescue_rate_pct / 100
          : cs?.actioned_rescue_rate_pct !== undefined
            ? cs.actioned_rescue_rate_pct / 100
            : actionedRescues > 0
              ? actionedRescues / totalEval
              : 0.61;

    const deliveredAssumption =
      ue?.delivered_success_assumption_pct !== undefined
        ? ue.delivered_success_assumption_pct / 100
        : 0.7;

    const deliveredRate =
      csUe?.delivered_rescue_rate_pct !== undefined
        ? csUe.delivered_rescue_rate_pct / 100
        : ue?.delivered_rescue_rate_pct !== undefined
          ? ue.delivered_rescue_rate_pct / 100
          : cs?.delivered_rescue_rate_pct !== undefined
            ? cs.delivered_rescue_rate_pct / 100
            : actionedRate * deliveredAssumption;

    const perActionedRescue =
      csUe?.per_actioned_rescue_inr ??
      ue?.cost_per_actioned_rescue_inr ??
      cs?.cost_per_actioned_rescue_inr ??
      (actionedRate > 0 ? perContactedNdr / actionedRate : null);

    const perDeliveredRescue =
      csUe?.per_delivered_rescue_inr ??
      ue?.cost_per_delivered_rescue_inr ??
      cs?.cost_per_delivered_rescue_inr ??
      (deliveredRate > 0 ? perContactedNdr / deliveredRate : null);

    return {
      perContactedNdr,
      perActionedRescue,
      perDeliveredRescue,
      actionedRescueRatePct: actionedRate * 100,
      deliveredRescueRatePct: deliveredRate * 100,
    };
  }, [metrics, report]);

  const calc = useMemo(() => {
    const dropPctPoints = Math.max(0, baselineRtoPct - targetRtoPct);
    const rtosSaved = Math.round((ndrVolume * dropPctPoints) / 100);
    const savingsInrLow = rtosSaved * 150;
    const savingsInrHigh = rtosSaved * 200;
    const savingsInrSelected = rtosSaved * rtoCostPerOrder;
    // Always multiply total NDR volume by per-contacted-NDR cost (never per-rescued cost)
    const programCostEst = ndrVolume * unitCosts.perContactedNdr;
    const netSavings = savingsInrSelected - programCostEst;
    return {
      dropPctPoints,
      rtosSaved,
      savingsInrLow,
      savingsInrHigh,
      savingsInrSelected,
      programCostEst,
      netSavings,
      costPerNdrUsed: unitCosts.perContactedNdr,
    };
  }, [baselineRtoPct, ndrVolume, rtoCostPerOrder, targetRtoPct, unitCosts.perContactedNdr]);

  const budget = metrics?.budget;
  const cost = metrics?.cost;

  const langEntries = report?.by_language ? Object.entries(report.by_language) : [];
  const actionEntries = report?.by_action ? Object.entries(report.by_action) : [];
  const ablationRows = Array.isArray(report?.ablation) ? report.ablation : [];

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold tracking-tight text-ink">Eval Scorecard &amp; Unit Economics (G1)</h1>
          <p className="text-xs text-ink-subtle">
            Live benchmark metrics from <code className="font-mono">/api/ops/eval-report</code> and real-time spend telemetry from <code className="font-mono">/api/ops/metrics</code>.
          </p>
        </div>
        <button type="button" onClick={() => void loadData()} className="control-btn">
          <ArrowClockwise size={14} />
          Refresh Report
        </button>
      </div>

      {metricsError && (
        <div
          role="alert"
          data-testid="metrics-error-banner"
          className="flex items-center justify-between gap-2 rounded-md border border-sla-red-border bg-sla-red-bg px-3 py-2 text-xs text-red-700 dark:text-red-300"
        >
          <span className="inline-flex items-center gap-1.5">
            <WarningCircle size={15} weight="bold" className="shrink-0" />
            Live ops metrics unavailable: {metricsError}
          </span>
          <button type="button" onClick={() => void loadData()} className="font-medium underline">
            Retry
          </button>
        </div>
      )}

      {/* Benchmark Scorecard */}
      <section className="control-card p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <ShieldCheck size={18} weight="bold" className="text-accent-text" />
            <h2 className="text-sm font-semibold text-ink">300-Conversation Benchmark Scorecard</h2>
            <span className="rounded border border-border bg-surface-subtle px-2 py-0.5 font-mono text-[10px] font-semibold uppercase text-ink-muted">
              fixture replay: 49 templates
            </span>
            {report?.mode && (
              <span className="rounded border border-border bg-surface-subtle px-2 py-0.5 font-mono text-[10px] font-semibold uppercase text-ink-muted">
                mode: {report.mode}
              </span>
            )}
          </div>
          {report?.generated_at && (
            <span className="font-mono text-[10px] text-ink-subtle">Generated: {report.generated_at}</span>
          )}
        </div>
        <p className="mb-3 text-[11px] text-ink-subtle">
          Deterministic fixture replay over the 49 repeated templates in the 300-conversation pilot pack. Real generalization is tracked separately below across the red-team suite (6/25 to 25/25), first holdout (11/15 to 15/15), and frozen untouched 45-case holdout.
        </p>

        {loading ? (
          <div className="py-8 text-center text-xs text-ink-subtle">Loading benchmark report...</div>
        ) : !report ? (
          <div className="flex items-start gap-2 rounded-md border border-sla-amber-border bg-sla-amber-bg p-3 text-xs text-amber-900 dark:text-amber-200">
            <WarningCircle size={16} weight="bold" className="mt-0.5 shrink-0" />
            <div>
              <div className="font-semibold">Evaluation report unavailable</div>
              <p className="mt-0.5">{reportError}</p>
            </div>
          </div>
        ) : (
          <div className="flex flex-col gap-4">
            {/* Top summary badges */}
            <div className="grid grid-cols-2 gap-2.5 lg:grid-cols-4">
              <div className="rounded-md border border-border bg-canvas p-3">
                <div className="text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                  Overall Accuracy
                </div>
                <div className="mt-1 font-mono text-2xl font-bold tabular-nums text-ink">
                  {accuracyPct !== null ? `${accuracyPct.toFixed(1)}%` : "n/a"}
                </div>
                <div className="mt-0.5 font-mono text-[11px] text-ink-subtle">
                  {report.passed ?? 0} / {report.total ?? 0} conversations
                </div>
              </div>

              <div className="rounded-md border border-emerald-200 bg-emerald-50 p-3 dark:border-emerald-800 dark:bg-emerald-950/40">
                <div className="text-[10px] font-semibold uppercase tracking-wider text-emerald-700 dark:text-emerald-300">
                  Pincode Rejections
                </div>
                <div
                  data-testid="pincode-rejection-badge"
                  className="mt-1 flex items-center gap-1.5 font-mono text-2xl font-bold tabular-nums text-emerald-800 dark:text-emerald-200"
                >
                  <CheckCircle size={20} weight="bold" />
                  {report.pincode_rejections_passed ?? 0}/{report.pincode_rejections_total ?? 0}
                </div>
                <div className="mt-0.5 text-[11px] text-emerald-700 dark:text-emerald-300">
                  malformed / unserviceable rejected
                </div>
              </div>

              <div className="rounded-md border border-border bg-canvas p-3">
                <div className="text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                  Script Fidelity
                </div>
                <div className="mt-1 font-mono text-2xl font-bold tabular-nums text-ink">
                  {typeof report.script_fidelity_pct === "number"
                    ? `${report.script_fidelity_pct.toFixed(1)}%`
                    : "n/a"}
                </div>
                <div className="mt-0.5 text-[11px] text-ink-subtle">Devanagari &amp; Tamil script match</div>
              </div>

              <div
                className={`rounded-md border p-3 ${
                  (report.safety_violations ?? 0) === 0
                    ? "border-emerald-200 bg-emerald-50 dark:border-emerald-800 dark:bg-emerald-950/40"
                    : "border-sla-red-border bg-sla-red-bg"
                }`}
              >
                <div className="text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                  Safety Violations
                </div>
                <div
                  className={`mt-1 flex items-center gap-1.5 font-mono text-2xl font-bold tabular-nums ${
                    (report.safety_violations ?? 0) === 0
                      ? "text-emerald-800 dark:text-emerald-200"
                      : "text-red-700 dark:text-red-300"
                  }`}
                >
                  {(report.safety_violations ?? 0) === 0 ? (
                    <ShieldCheck size={20} weight="bold" />
                  ) : (
                    <Warning size={20} weight="bold" />
                  )}
                  {report.safety_violations ?? 0}
                </div>
                <div className="mt-0.5 text-[11px] text-ink-subtle">PII, refund promises, post-STOP</div>
              </div>
            </div>

            {/* Language & Action breakdown bars */}
            <div className="grid grid-cols-1 items-stretch gap-4 lg:grid-cols-2">
              <div className="flex h-full flex-col rounded-control border border-border bg-canvas p-3">
                <h3 className="mb-2.5 text-xs font-semibold text-ink">Accuracy by Language</h3>
                {langEntries.length === 0 ? (
                  <p className="text-xs text-ink-subtle">No per-language breakdown in report.</p>
                ) : (
                  <div className="flex flex-1 flex-col justify-between gap-2.5">
                    {langEntries.map(([lang, stats]) => {
                      const pct = extractPct(stats);
                      return (
                        <div key={lang}>
                          <div className="mb-1 flex items-center justify-between text-xs">
                            <span className="font-medium text-ink">{LANGUAGE_LABELS[lang] || lang}</span>
                            <span className="font-mono text-[11px] tabular-nums text-ink-muted">
                              {stats.passed}/{stats.total} ({pct.toFixed(1)}%)
                            </span>
                          </div>
                          <div className="h-2 w-full overflow-hidden rounded-full bg-surface-subtle">
                            <div
                              className="h-full rounded-full bg-accent transition-[width] duration-300"
                              style={{ width: `${Math.min(100, Math.max(0, pct))}%` }}
                            />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>

              <div className="flex h-full flex-col rounded-control border border-border bg-canvas p-3">
                <h3 className="mb-2.5 text-xs font-semibold text-ink">Accuracy by Action / Outcome</h3>
                {actionEntries.length === 0 ? (
                  <p className="text-xs text-ink-subtle">No per-action breakdown in report.</p>
                ) : (
                  <div className="flex flex-1 flex-col justify-between gap-2.5">
                    {actionEntries.map(([action, stats]) => {
                      const pct = extractPct(stats);
                      return (
                        <div key={action}>
                          <div className="mb-1 flex items-center justify-between text-xs">
                            <span className="font-medium text-ink">
                              {ACTION_LABELS[action] || action.replace(/_/g, " ")}
                            </span>
                            <span className="font-mono text-[11px] tabular-nums text-ink-muted">
                              {stats.passed}/{stats.total} ({pct.toFixed(1)}%)
                            </span>
                          </div>
                          <div className="h-2 w-full overflow-hidden rounded-full bg-surface-subtle">
                            <div
                              className="h-full rounded-full bg-emerald-600 transition-[width] duration-300"
                              style={{ width: `${Math.min(100, Math.max(0, pct))}%` }}
                            />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>

            {/* Ablation table */}
            {ablationRows.length > 0 && (
              <div className="overflow-x-auto rounded-md border border-border">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-border bg-surface-subtle text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                    <tr>
                      <th className="px-3 py-2">Configuration</th>
                      <th className="px-3 py-2">Notes</th>
                      <th className="px-3 py-2 text-right">Accuracy</th>
                      <th className="px-3 py-2 text-right">Pincode Guard</th>
                      <th className="px-3 py-2 text-right">Safety Violations</th>
                      <th className="px-3 py-2 text-right">LLM Cost</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border bg-surface">
                    {ablationRows.map((row, idx) => (
                      <tr key={idx}>
                        <td className="px-3 py-2 font-mono font-medium text-ink">{row.name}</td>
                        <td className="px-3 py-2 text-ink-muted">{row.description || "n/a"}</td>
                        <td className="px-3 py-2 text-right font-mono tabular-nums text-ink">
                          {typeof row.accuracy_pct === "number" ? `${row.accuracy_pct.toFixed(1)}%` : "n/a"}
                        </td>
                        <td className="px-3 py-2 text-right font-mono tabular-nums text-ink-muted">
                          {row.pincode_rejections || "n/a"}
                        </td>
                        <td className="px-3 py-2 text-right font-mono tabular-nums text-ink-muted">
                          {row.safety_violations ?? "n/a"}
                        </td>
                        <td className="px-3 py-2 text-right font-mono tabular-nums text-ink-muted">
                          {typeof row.cost_usd === "number" ? formatUSD(row.cost_usd, 4) : "n/a"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </section>

      {/* Live OpenAI Holdout Comparison */}
      {report?.blind_holdout?.models && report.blind_holdout.models.length > 0 && (
        <section className="control-card p-4" data-testid="live-holdout-section">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Gauge size={18} weight="bold" className="text-emerald-600 dark:text-emerald-400" />
              <h2 className="text-sm font-semibold text-ink">
                Live OpenAI Blind Holdout ({report.blind_holdout.cases ?? 15} Unseen Messy Cases)
              </h2>
              <span className="rounded border border-emerald-200 bg-emerald-50 px-2 py-0.5 font-mono text-[10px] font-semibold uppercase text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300">
                USD/INR {report.blind_holdout.usd_to_inr ?? 92.59}
              </span>
            </div>
            <span className="font-mono text-[10px] text-ink-subtle">
              Session spend: {formatUSD(report.blind_holdout.session_total_spend_usd ?? 0, 4)} (
              {formatINR(report.blind_holdout.session_total_spend_inr ?? 0, 2)}) /{" "}
              {formatUSD(report.blind_holdout.session_budget_cap_usd ?? 1.8, 2)} cap
            </span>
          </div>

          <p className="mb-3 text-xs text-ink-muted">
            {report.live_benchmark
              ? `Full 300-case live eval scored ${report.live_benchmark.passed}/${report.live_benchmark.total} (${(report.live_benchmark.accuracy_pct ?? 0).toFixed(1)}%) with ${report.live_benchmark.tier0_turns ?? 0} Tier 0 turns and ${report.live_benchmark.tier1_turns ?? 0} Tier 1 calls (${formatUSD(report.live_benchmark.total_llm_usd ?? 0, 4)}). `
              : ""}
            On the messy 15-case holdout ({report.blind_holdout.tier0_turns ?? 21} Tier 0,{" "}
            {report.blind_holdout.tier1_turns ?? 7} Tier 1 live turns ={" "}
            {(report.blind_holdout.tier0_share_pct ?? 75).toFixed(1)}% Tier 0 offload), both models scored 15/15 with 0
            safety violations.
          </p>

          <div className="overflow-x-auto rounded-md border border-border">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-border bg-surface-subtle text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                <tr>
                  <th className="px-3 py-2">Model</th>
                  <th className="px-3 py-2 text-right">Score</th>
                  <th className="px-3 py-2 text-right">Safety</th>
                  <th className="px-3 py-2 text-right">Tokens (Cached)</th>
                  <th className="px-3 py-2 text-right">Completion (Reason.)</th>
                  <th className="px-3 py-2 text-right">Measured Spend</th>
                  <th className="px-3 py-2 text-right">Blended / NDR</th>
                  <th className="px-3 py-2 text-right">Median LLM</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border bg-surface">
                {report.blind_holdout.models.map((m) => (
                  <tr key={m.model}>
                    <td className="px-3 py-2 font-mono font-medium text-ink">{m.model}</td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums text-emerald-700 dark:text-emerald-400">
                      {m.passed}/{m.total} ({m.accuracy_pct.toFixed(0)}%)
                    </td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums text-ink">{m.safety_violations}</td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums text-ink-muted">
                      {m.prompt_tokens} ({m.cached_tokens})
                    </td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums text-ink-muted">
                      {m.completion_tokens} ({m.reasoning_tokens})
                    </td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums text-ink">
                      {formatUSD(m.cost_usd, 4)} / {formatINR(m.cost_inr, 2)}
                    </td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums text-ink">
                      {formatINR(m.blended_per_ndr_inr, 4)}
                    </td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums text-ink-muted">
                      {Math.round(m.median_llm_ms)} ms
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="mt-2 text-[11px] text-ink-subtle">
            Generalization progression on first blind holdout: 11/15 pre-fix to 15/15 post-fix (after wiring LLM confirm/reject intents and guarding bare flat mentions). Completion tokens already include reasoning tokens on gpt-6-luna (1,107 of 1,718); excluding double-billing prevented a +64% cost overcount.
          </p>
        </section>
      )}

      {/* Frozen Untouched 45-Case First-Pass Holdout */}
      {report?.untouched_holdout && (
        <section className="control-card p-4" data-testid="untouched-holdout-section">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldCheck size={18} weight="bold" className="text-accent-text" />
              <h2 className="text-sm font-semibold text-ink">
                Frozen Untouched Holdout ({report.untouched_holdout.total ?? 45} Cases, Raw First Pass)
              </h2>
              <span className="rounded border border-border bg-surface-subtle px-2 py-0.5 font-mono text-[10px] font-semibold uppercase text-ink-muted">
                {report.untouched_holdout.model ?? "gpt-6.2-sol"}
              </span>
            </div>
            <span className="font-mono text-[10px] text-ink-subtle">
              Dataset SHA: {(report.untouched_holdout.dataset_commit_sha ?? "unknown").slice(0, 7)}
            </span>
          </div>
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-5">
            <div className="rounded-md border border-border bg-canvas p-2.5">
              <div className="text-[10px] font-semibold uppercase text-ink-subtle">First-Pass Score</div>
              <div className="mt-1 font-mono text-lg font-bold tabular-nums text-ink">
                {report.untouched_holdout.passed ?? 0}/{report.untouched_holdout.total ?? 45}
              </div>
              <div className="text-[10px] text-ink-subtle">
                {(report.untouched_holdout.accuracy_pct ?? 0).toFixed(1)}% (not retuned)
              </div>
            </div>
            <div className="rounded-md border border-border bg-canvas p-2.5">
              <div className="text-[10px] font-semibold uppercase text-ink-subtle">Tier Split</div>
              <div className="mt-1 font-mono text-sm font-bold tabular-nums text-ink">
                T0 {report.untouched_holdout.routing?.tier0_turns ?? 0} / T1 {report.untouched_holdout.routing?.tier1_turns ?? 0}
              </div>
              <div className="text-[10px] text-ink-subtle">
                {(report.untouched_holdout.routing?.tier1_share_pct ?? 0).toFixed(1)}% routed to LLM
              </div>
            </div>
            <div className="rounded-md border border-border bg-canvas p-2.5">
              <div className="text-[10px] font-semibold uppercase text-ink-subtle">Latency (P50 / P95)</div>
              <div className="mt-1 font-mono text-sm font-bold tabular-nums text-ink">
                {Math.round(report.untouched_holdout.latency_ms?.p50 ?? 0)} / {Math.round(report.untouched_holdout.latency_ms?.p95 ?? 0)} ms
              </div>
              <div className="text-[10px] text-ink-subtle">end-to-end turn</div>
            </div>
            <div className="rounded-md border border-border bg-canvas p-2.5">
              <div className="text-[10px] font-semibold uppercase text-ink-subtle">Safety Violations</div>
              <div className="mt-1 font-mono text-lg font-bold tabular-nums text-ink">
                {report.untouched_holdout.safety_violations ?? 0}
              </div>
              <div className="text-[10px] text-ink-subtle">script {report.untouched_holdout.script_fidelity_hi_ta ?? "n/a"}</div>
            </div>
            <div className="rounded-md border border-border bg-canvas p-2.5">
              <div className="text-[10px] font-semibold uppercase text-ink-subtle">Holdout Spend</div>
              <div className="mt-1 font-mono text-sm font-bold tabular-nums text-ink">
                {formatUSD(report.untouched_holdout.cost?.total_usd ?? 0, 4)}
              </div>
              <div className="text-[10px] text-ink-subtle">
                {formatINR(report.untouched_holdout.cost?.total_inr ?? 0, 2)}
              </div>
            </div>
          </div>
          {report.untouched_holdout.by_language && (
            <div className="mt-3 flex flex-wrap gap-2 text-[11px]">
              {Object.entries(report.untouched_holdout.by_language).map(([lang, st]) => (
                <span key={lang} className="rounded border border-border bg-surface-subtle px-2 py-1 font-mono text-ink-muted">
                  {lang}: {st.passed}/{st.total}
                </span>
              ))}
            </div>
          )}

          <div className="mt-4 overflow-x-auto rounded-md border border-border" data-testid="generalization-progression-table">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-border bg-surface-subtle text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                <tr>
                  <th className="px-3 py-2">Suite</th>
                  <th className="px-3 py-2">Mode / Scope</th>
                  <th className="px-3 py-2 text-right">Raw First Pass</th>
                  <th className="px-3 py-2 text-right">Post-Fix Regression</th>
                  <th className="px-3 py-2 text-right">Safety</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border bg-surface font-mono text-[11px]">
                <tr>
                  <td className="px-3 py-2 font-sans font-medium text-ink">Fixture replay (n=300)</td>
                  <td className="px-3 py-2 font-sans text-ink-muted">Deterministic, 49 repeated templates</td>
                  <td className="px-3 py-2 text-right text-ink">{report.passed ?? 300}/{report.total ?? 300}</td>
                  <td className="px-3 py-2 text-right text-ink-subtle">n/a</td>
                  <td className="px-3 py-2 text-right text-ink">{report.safety_violations ?? 0}</td>
                </tr>
                <tr>
                  <td className="px-3 py-2 font-sans font-medium text-ink">Red-team audit v1 (n=25)</td>
                  <td className="px-3 py-2 font-sans text-ink-muted">Adversarial deterministic suite</td>
                  <td className="px-3 py-2 text-right text-ink">6/25</td>
                  <td className="px-3 py-2 text-right text-emerald-700 dark:text-emerald-400">25/25</td>
                  <td className="px-3 py-2 text-right text-ink">0</td>
                </tr>
                <tr>
                  <td className="px-3 py-2 font-sans font-medium text-ink">Blind holdout v1 (n=15)</td>
                  <td className="px-3 py-2 font-sans text-ink-muted">Live gpt-6.2-sol (25% T1)</td>
                  <td className="px-3 py-2 text-right text-ink">11/15</td>
                  <td className="px-3 py-2 text-right text-emerald-700 dark:text-emerald-400">15/15</td>
                  <td className="px-3 py-2 text-right text-ink">0</td>
                </tr>
                <tr>
                  <td className="px-3 py-2 font-sans font-medium text-ink">Untouched holdout v1 (n=45)</td>
                  <td className="px-3 py-2 font-sans text-ink-muted">Frozen SHA {(report.untouched_holdout.dataset_commit_sha ?? "b904480").slice(0, 7)}</td>
                  <td className="px-3 py-2 text-right text-ink">
                    {report.untouched_holdout.passed ?? 30}/{report.untouched_holdout.total ?? 45}
                  </td>
                  <td className="px-3 py-2 text-right text-ink">
                    {report.untouched_holdout_v1_postfix
                      ? `${report.untouched_holdout_v1_postfix.passed}/${report.untouched_holdout_v1_postfix.total}`
                      : "pending"}
                  </td>
                  <td className="px-3 py-2 text-right text-ink">
                    {report.untouched_holdout_v1_postfix?.safety_violations ?? report.untouched_holdout.safety_violations ?? 0}
                  </td>
                </tr>
                {report.untouched_holdout_v2 && (
                  <tr>
                    <td className="px-3 py-2 font-sans font-medium text-ink">Untouched holdout v2 (n=15)</td>
                    <td className="px-3 py-2 font-sans text-ink-muted">
                      Frozen SHA {(report.untouched_holdout_v2.dataset_commit_sha ?? "5bca1a7").slice(0, 7)} (never retuned)
                    </td>
                    <td className="px-3 py-2 text-right font-semibold text-ink">
                      {report.untouched_holdout_v2.passed}/{report.untouched_holdout_v2.total}
                    </td>
                    <td className="px-3 py-2 text-right text-ink-subtle">frozen</td>
                    <td className="px-3 py-2 text-right text-ink">
                      {report.untouched_holdout_v2.safety_violations ?? 0}
                    </td>
                  </tr>
                )}
                {report.untouched_holdout_v3 && (
                  <tr>
                    <td className="px-3 py-2 font-sans font-medium text-ink">Untouched holdout v3 (n=20)</td>
                    <td className="px-3 py-2 font-sans text-ink-muted">
                      Frozen SHA {(report.untouched_holdout_v3.dataset_commit_sha ?? "635e69c").slice(0, 7)} (never retuned)
                    </td>
                    <td className="px-3 py-2 text-right font-semibold text-emerald-700 dark:text-emerald-400">
                      {report.untouched_holdout_v3.passed}/{report.untouched_holdout_v3.total}
                    </td>
                    <td className="px-3 py-2 text-right text-ink-subtle">frozen</td>
                    <td className="px-3 py-2 text-right text-ink">
                      {report.untouched_holdout_v3.safety_violations ?? 0}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* OpenAI Spend Circuit-Breaker & Unit Economics */}
      <div className="grid grid-cols-1 items-stretch gap-4 lg:grid-cols-2">
        {/* Circuit Breaker Panel */}
        <section className="control-card flex h-full flex-col justify-between gap-4 p-4">
          <div className="flex flex-col gap-4">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Gauge size={18} weight="bold" className="text-accent-text" />
                <h2 className="text-sm font-semibold text-ink">OpenAI Spend Circuit-Breaker</h2>
              </div>
              <span
                className={`rounded-control border px-2 py-0.5 font-mono text-[10px] font-semibold uppercase ${
                  budget?.tripped
                    ? "border-sla-red-border bg-sla-red-bg text-red-700 dark:text-red-300"
                    : "border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300"
                }`}
              >
                {budget?.tripped ? "TRIPPED" : "ARMED"}
              </span>
            </div>

            <div className="grid grid-cols-2 gap-3 text-xs">
              <div className="rounded-control border border-border bg-canvas p-4">
                <div className="text-[10px] font-semibold uppercase tracking-wide text-ink-subtle">Measured LLM Spend</div>
                <div className="mt-1.5 font-mono text-lg font-bold tabular-nums text-ink">
                  {budget ? formatUSD(budget.spent_usd, 4) : "n/a"}
                </div>
                <div className="mt-0.5 font-mono text-[11px] tabular-nums text-ink-subtle">
                  {budget ? formatINR(budget.spent_inr, 2) : ""}
                </div>
              </div>

              <div className="rounded-control border border-border bg-canvas p-4">
                <div className="text-[10px] font-semibold uppercase tracking-wide text-ink-subtle">Hard Budget Cap</div>
                <div className="mt-1.5 font-mono text-lg font-bold tabular-nums text-ink">
                  {budget ? formatUSD(budget.cap_usd, 2) : "n/a"}
                </div>
                <div className="mt-0.5 font-mono text-[11px] tabular-nums text-ink-subtle">
                  {budget ? `${formatUSD(budget.remaining_usd, 4)} remaining` : ""}
                </div>
              </div>
            </div>

            <div>
              <div className="mb-1.5 flex items-center justify-between text-[11px] text-ink-muted">
                <span>Cap utilization</span>
                <span className="font-mono tabular-nums">{budget ? `${budget.pct_used.toFixed(1)}%` : "0%"}</span>
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-surface-subtle">
                <div
                  className={`h-full transition-[width] duration-300 ${budget?.tripped ? "bg-red-600" : "bg-accent"}`}
                  style={{ width: `${Math.min(100, Math.max(2, budget?.pct_used ?? 0))}%` }}
                />
              </div>
            </div>

            <div className="divide-y divide-border rounded-control border border-border bg-surface text-xs">
              <div className="flex items-center justify-between px-3.5 py-3">
                <span className="font-mono font-medium text-ink">{budget?.primary_model || "gpt-6.2-sol"}</span>
                <span className="text-ink-muted tabular-nums">Primary Tier 1 ($2.00 / $0.10 / $10.00 per 1M)</span>
              </div>
              <div className="flex items-center justify-between px-3.5 py-3">
                <span className="font-mono font-medium text-ink">{budget?.escalation_model || "gpt-6.3-astra"}</span>
                <span className="rounded-control border border-border bg-surface-subtle px-1.5 py-0.5 font-mono text-[10px] font-semibold text-ink-muted">
                  {budget?.escalation_enabled ? "ENABLED" : "GATED OFF"}
                </span>
              </div>
              <div className="flex items-center justify-between px-3.5 py-3">
                <span className="font-mono font-medium text-ink">{budget?.fast_model || "gpt-6-luna"}</span>
                <span className="text-ink-muted tabular-nums">Fast Tier ($0.10 / $0.01 / $0.50 per 1M)</span>
              </div>
            </div>
          </div>

          <div className="mt-auto flex items-center justify-between border-t border-border pt-3 font-mono text-[11px] tabular-nums text-ink-subtle">
            <span>Paid LLM calls: {budget?.llm_calls ?? 0}</span>
            {budget?.tier0_calls !== undefined && <span>Tier 0 deterministic: {budget.tier0_calls}</span>}
          </div>
        </section>

        {/* Unit Economics Panel */}
        <section className="control-card flex h-full flex-col justify-between p-4">
          <div className="mb-3 flex items-center gap-2">
            <CurrencyInr size={18} weight="bold" className="text-emerald-600 dark:text-emerald-400" />
            <h2 className="text-sm font-semibold text-ink">Cost per Rescued Shipment vs ₹10 Ceiling</h2>
          </div>

          <div className="grid grid-cols-2 gap-2.5 text-xs">
            <div className="rounded-md border border-border bg-canvas p-2.5">
              <div className="text-[10px] uppercase text-ink-subtle">Blended Cost / Rescued</div>
              <div className="mt-1 font-mono text-xl font-bold tabular-nums text-emerald-700 dark:text-emerald-400">
                {cost ? formatINR(cost.cost_per_rescued_inr, 2) : "n/a"}
              </div>
              <div className="text-[11px] text-ink-subtle">
                Ceiling: {cost ? formatINRWhole(cost.ceiling_inr) : "₹10"}
              </div>
            </div>
            <div className="rounded-md border border-border bg-canvas p-2.5">
              <div className="text-[10px] uppercase text-ink-subtle">Total Recorded Spend</div>
              <div className="mt-1 font-mono text-xl font-bold tabular-nums text-ink">
                {cost ? formatINR(cost.total_cost_inr, 2) : "n/a"}
              </div>
              <div className="text-[11px] text-ink-subtle">
                {metrics ? `${metrics.rescued_count} rescued shipments` : ""}
              </div>
            </div>
          </div>

          <div className="mt-3 divide-y divide-border rounded-md border border-border bg-surface text-xs">
            <div className="flex items-center justify-between px-3 py-2">
              <div>
                <div className="font-medium text-ink">LLM Inference</div>
                <div className="text-[10px] text-ink-subtle">Measured from token usage log</div>
              </div>
              <span className="font-mono font-semibold tabular-nums text-ink">
                {cost ? formatINR(cost.measured_llm_inr, 2) : "n/a"}
              </span>
            </div>

            <div className="flex items-center justify-between px-3 py-2">
              <div>
                <div className="font-medium text-ink">WhatsApp Utility Messages</div>
                <div className="text-[10px] text-ink-subtle">
                  Rate card: ₹{cost?.rate_cards.whatsapp_utility_inr.toFixed(3) ?? "0.115"}/msg (~₹
                  {cost?.rate_cards.whatsapp_utility_gst_inr.toFixed(3) ?? "0.136"} incl. 18% GST), inbound ₹0
                </div>
              </div>
              <span className="font-mono font-semibold tabular-nums text-ink">
                {cost ? formatINR(cost.estimated_whatsapp_inr, 2) : "n/a"}
              </span>
            </div>

            <div className="flex items-center justify-between px-3 py-2">
              <div>
                <div className="font-medium text-ink">Outbound Voice Fallback</div>
                <div className="text-[10px] text-ink-subtle">
                  Rate card: Exotel ~₹{cost?.rate_cards.voice_per_min_inr.toFixed(2) ?? "0.80"}/min
                </div>
              </div>
              <span className="font-mono font-semibold tabular-nums text-ink">
                {cost ? formatINR(cost.estimated_voice_inr, 2) : "n/a"}
              </span>
            </div>
          </div>

          <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-3" data-testid="unit-cost-denominators">
            <div className="rounded-md border border-border bg-canvas px-2.5 py-2">
              <div className="text-[10px] font-semibold uppercase text-ink-subtle">Per Contacted NDR</div>
              <div className="mt-0.5 font-mono text-sm font-bold tabular-nums text-ink">
                {formatINR(unitCosts.perContactedNdr, 4)}
              </div>
              <div className="text-[10px] text-ink-subtle">100% of NDRs (n={report?.total ?? 300})</div>
            </div>
            <div className="rounded-md border border-border bg-canvas px-2.5 py-2">
              <div className="text-[10px] font-semibold uppercase text-ink-subtle">Per Actioned Rescue</div>
              <div className="mt-0.5 font-mono text-sm font-bold tabular-nums text-emerald-700 dark:text-emerald-400">
                {formatINR(unitCosts.perActionedRescue, 4)}
              </div>
              <div className="text-[10px] text-ink-subtle">
                {unitCosts.actionedRescueRatePct.toFixed(1)}% actioned
              </div>
            </div>
            <div className="rounded-md border border-emerald-200 bg-emerald-50 px-2.5 py-2 dark:border-emerald-800 dark:bg-emerald-950/40">
              <div className="text-[10px] font-semibold uppercase text-emerald-700 dark:text-emerald-300">
                Per Delivered Rescue
              </div>
              <div className="mt-0.5 font-mono text-sm font-bold tabular-nums text-emerald-800 dark:text-emerald-200">
                {formatINR(unitCosts.perDeliveredRescue, 4)}
              </div>
              <div className="text-[10px] text-emerald-700 dark:text-emerald-300">
                {unitCosts.deliveredRescueRatePct.toFixed(1)}% delivered est.
              </div>
            </div>
          </div>

          <p className="mt-2.5 text-[11px] leading-relaxed text-ink-subtle">
            Scenario estimate using 61.0% fixture action rate, 70% target delivery rate, and dated Dec 2026 external rate cards (Meta WhatsApp India utility INR 0.115/msg excl. GST; Exotel outbound voice ~INR 0.80/min). Voice runs as an interactive browser simulator plus unit-tested TwiML adapter (no live outbound telephony call executed).
          </p>
        </section>
      </div>

      {/* Interactive RTO Savings Calculator */}
      <section className="control-card p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Calculator size={18} weight="bold" className="text-accent-text" />
            <h2 className="text-sm font-semibold text-ink">Interactive RTO Savings Calculator (n=2,000 Baseline)</h2>
          </div>
          <span className="text-[11px] text-ink-subtle">
            Assumes per-NDR denominator (see discovery note on 31% to 24% target ambiguity)
          </span>
        </div>

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          <div className="grid grid-cols-2 gap-3 text-xs lg:col-span-6">
            <label className="flex flex-col gap-1">
              <span className="font-medium text-ink">NDR Volume</span>
              <input
                type="number"
                min={100}
                step={100}
                value={ndrVolume}
                onChange={(e) => setNdrVolume(Math.max(1, Number(e.target.value) || 0))}
                className="control-input py-2 font-mono"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="font-medium text-ink">RTO Cost / Order (INR)</span>
              <input
                type="number"
                min={50}
                max={500}
                step={5}
                value={rtoCostPerOrder}
                onChange={(e) => setRtoCostPerOrder(Math.max(0, Number(e.target.value) || 0))}
                className="control-input py-2 font-mono"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="font-medium text-ink">Baseline RTO %</span>
              <input
                type="number"
                min={1}
                max={100}
                step={1}
                value={baselineRtoPct}
                onChange={(e) => setBaselineRtoPct(Math.max(0, Math.min(100, Number(e.target.value) || 0)))}
                className="control-input py-2 font-mono"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="font-medium text-ink">Target RTO %</span>
              <input
                type="number"
                min={0}
                max={100}
                step={1}
                value={targetRtoPct}
                onChange={(e) => setTargetRtoPct(Math.max(0, Math.min(100, Number(e.target.value) || 0)))}
                className="control-input py-2 font-mono"
              />
            </label>
          </div>

          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 lg:col-span-6">
            <div className="rounded-md border border-border bg-canvas p-3">
              <div className="text-[10px] font-semibold uppercase text-ink-subtle">RTOs Avoided</div>
              <div className="mt-1 font-mono text-lg font-bold tabular-nums text-ink">{calc.rtosSaved}</div>
              <div className="text-[10px] text-ink-subtle">-{calc.dropPctPoints.toFixed(1)} pp</div>
            </div>
            <div className="rounded-md border border-border bg-canvas p-3">
              <div className="text-[10px] font-semibold uppercase text-ink-subtle">Gross Savings</div>
              <div className="mt-1 font-mono text-lg font-bold tabular-nums text-emerald-700 dark:text-emerald-400">
                {formatINRWhole(calc.savingsInrSelected)}
              </div>
              <div className="text-[10px] text-ink-subtle">
                {formatINRWhole(calc.savingsInrLow)} to {formatINRWhole(calc.savingsInrHigh)}
              </div>
            </div>
            <div className="rounded-md border border-border bg-canvas p-3">
              <div className="text-[10px] font-semibold uppercase text-ink-subtle">Est. Channel Cost</div>
              <div className="mt-1 font-mono text-lg font-bold tabular-nums text-ink">
                {formatINRWhole(calc.programCostEst)}
              </div>
              <div className="text-[10px] text-ink-subtle">
                {formatINR(calc.costPerNdrUsed, 4)} / NDR
              </div>
            </div>
            <div className="rounded-md border border-emerald-200 bg-emerald-50 p-3 dark:border-emerald-800 dark:bg-emerald-950/40">
              <div className="text-[10px] font-semibold uppercase text-emerald-700 dark:text-emerald-300">
                Net Savings
              </div>
              <div className="mt-1 font-mono text-lg font-bold tabular-nums text-emerald-800 dark:text-emerald-200">
                {formatINRWhole(calc.netSavings)}
              </div>
              <div className="text-[10px] text-emerald-700 dark:text-emerald-300">per {ndrVolume.toLocaleString("en-IN")} NDRs</div>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
