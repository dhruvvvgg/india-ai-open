"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  ArrowClockwise,
  CheckCircle,
  FloppyDisk,
  LockKey,
  SlidersHorizontal,
} from "@phosphor-icons/react";
import { api } from "@/lib/api";
import type { BrandConfig } from "@/lib/types";
import {
  ACTION_LABELS,
  ALL_ACTIONS,
  ALL_LANGUAGES,
  formatINRWhole,
  LANGUAGE_LABELS,
  TONE_OPTIONS,
} from "@/lib/format";
import { useToast } from "@/components/Toast";

export default function BrandsPage() {
  const { pushToast } = useToast();

  const [brands, setBrands] = useState<BrandConfig[]>([]);
  const [selectedName, setSelectedName] = useState<string>("");
  const [draft, setDraft] = useState<BrandConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [adminToken, setAdminToken] = useState("");

  const loadBrands = useCallback(async () => {
    setLoading(true);
    try {
      const list = await api.listBrands();
      const sorted = [...list].sort((a, b) => {
        if (a.brand === "default") return -1;
        if (b.brand === "default") return 1;
        return a.brand.localeCompare(b.brand);
      });
      setBrands(sorted);
      setSelectedName((prev) => {
        if (prev && sorted.some((b) => b.brand === prev)) {
          const current = sorted.find((b) => b.brand === prev);
          if (current) setDraft({ ...current });
          return prev;
        }
        const first = sorted[0];
        if (first) setDraft({ ...first });
        return first?.brand ?? "";
      });
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Failed to load brand policies.");
    } finally {
      setLoading(false);
    }
  }, [pushToast]);

  useEffect(() => {
    void loadBrands();
  }, [loadBrands]);

  const selectBrand = (b: BrandConfig) => {
    setSelectedName(b.brand);
    setDraft({
      ...b,
      allowed_actions: [...(b.allowed_actions || [])],
      languages: [...(b.languages || [])],
    });
  };

  const toggleAction = (action: string) => {
    if (!draft) return;
    const set = new Set(draft.allowed_actions);
    if (set.has(action)) {
      if (set.size <= 1) {
        pushToast("info", "At least one allowed action must remain enabled.");
        return;
      }
      set.delete(action);
    } else {
      set.add(action);
    }
    setDraft({ ...draft, allowed_actions: Array.from(set) });
  };

  const toggleLanguage = (lang: string) => {
    if (!draft) return;
    const set = new Set(draft.languages);
    if (set.has(lang)) {
      if (set.size <= 1) {
        pushToast("info", "At least one language must remain enabled.");
        return;
      }
      set.delete(lang);
    } else {
      set.add(lang);
    }
    setDraft({ ...draft, languages: Array.from(set) });
  };

  const handleSave = async () => {
    if (!draft || saving) return;
    setSaving(true);
    try {
      const updated = await api.updateBrand(
        draft.brand,
        {
          tone: draft.tone,
          allowed_actions: draft.allowed_actions,
          languages: draft.languages,
          voice_fallback_enabled: draft.voice_fallback_enabled,
          voice_min_cod_inr: Number(draft.voice_min_cod_inr),
          max_reminders: 1,
          allow_discounts: false,
        },
        adminToken
      );
      setBrands((prev) => prev.map((b) => (b.brand === draft.brand ? { ...b, ...updated } : b)));
      setDraft({ ...draft, ...updated });
      pushToast("success", `Saved policy for ${draft.brand}.`);
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Failed to save brand policy.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold tracking-tight text-ink">Brand Policy Configurator (G2)</h1>
          <p className="text-xs text-ink-subtle">
            Configure tone, allowed TMS actions, supported languages, and voice escalation thresholds for all 10 pilot brands plus default.
          </p>
        </div>
        <button type="button" onClick={() => void loadBrands()} className="control-btn">
          <ArrowClockwise size={14} />
          Reload Policies
        </button>
      </div>

      <div className="grid grid-cols-1 gap-3 lg:h-[calc(100dvh-148px)] lg:min-h-[580px] lg:grid-cols-12 lg:items-stretch">
        {/* Left brand selector */}
        <section className="control-card flex min-h-0 flex-col overflow-hidden lg:col-span-4 lg:h-full xl:col-span-3">
          <div className="shrink-0 border-b border-border px-3 py-2 text-[11px] font-semibold uppercase tracking-wider text-ink-subtle tabular-nums">
            Brands ({brands.length})
          </div>
          <div className="ops-scroll min-h-0 flex-1 divide-y divide-border overflow-y-auto">
            {loading ? (
              <div className="p-4 text-center text-xs text-ink-subtle">Loading brands...</div>
            ) : (
              brands.map((b) => {
                const selected = b.brand === selectedName;
                return (
                  <button
                    key={b.brand}
                    type="button"
                    onClick={() => selectBrand(b)}
                    data-testid={`brand-item-${b.brand}`}
                    className={`flex w-full items-center justify-between px-3 py-2.5 text-left transition-colors ${
                      selected
                        ? "border-l-2 border-l-accent bg-accent-soft/60"
                        : "border-l-2 border-l-transparent hover:bg-surface-subtle"
                    }`}
                  >
                    <div className="min-w-0">
                      <div className="truncate text-xs font-semibold text-ink">
                        {b.brand === "default" ? "default (Fallback)" : b.brand}
                      </div>
                      <div className="mt-0.5 text-[10px] text-ink-subtle tabular-nums">
                        {b.tone.replace(/_/g, " ")} | Voice min {formatINRWhole(b.voice_min_cod_inr)}
                      </div>
                    </div>
                    <span className="shrink-0 rounded border border-border bg-surface px-1.5 py-0.5 font-mono text-[10px] text-ink-muted tabular-nums">
                      {b.allowed_actions.length}A / {b.languages.length}L
                    </span>
                  </button>
                );
              })
            )}
          </div>
        </section>

        {/* Right editor */}
        <section className="control-card flex min-h-0 flex-col overflow-hidden lg:col-span-8 lg:h-full xl:col-span-9">
          {!draft ? (
            <div className="flex flex-col items-center justify-center p-12 text-center text-xs text-ink-subtle">
              <SlidersHorizontal size={28} className="mb-2" />
              Select a brand to edit its rescue policy.
            </div>
          ) : (
            <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
              <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-border bg-surface-subtle px-4 py-3">
                <div className="min-w-0">
                  <h2 className="text-sm font-semibold text-ink">
                    {draft.brand === "default" ? "default (Fallback Policy)" : draft.brand}
                  </h2>
                  <p className="text-[11px] text-ink-subtle">
                    Changes persist in the backend database and apply immediately to subsequent turns.
                  </p>
                </div>
                <div className="flex shrink-0 flex-nowrap items-center gap-2">
                  <input
                    id="brand-admin-token"
                    type="password"
                    autoComplete="off"
                    value={adminToken}
                    onChange={(e) => setAdminToken(e.target.value)}
                    placeholder="Ops Admin Token (to save)"
                    aria-label="Ops Admin Token"
                    data-testid="brand-admin-token-input"
                    className="control-input w-44 py-1.5 font-mono text-xs sm:w-52"
                  />
                  <button
                    type="button"
                    onClick={() => void handleSave()}
                    disabled={saving}
                    data-testid="save-brand-button"
                    className="control-btn-primary shrink-0 px-4 py-1.5"
                  >
                    <FloppyDisk size={14} weight="bold" />
                    {saving ? "Saving..." : "Save Policy"}
                  </button>
                </div>
              </div>

              <div className="ops-scroll flex min-h-0 flex-1 flex-col justify-between gap-6 overflow-y-auto p-5">
                <div className="grid grid-cols-1 content-start gap-6 md:grid-cols-2">
                  {/* Tone */}
                  <div className="flex flex-col gap-1.5">
                    <label htmlFor="brand-tone" className="text-xs font-semibold text-ink">
                      Messaging Tone
                    </label>
                    <select
                      id="brand-tone"
                      value={draft.tone}
                      onChange={(e) => setDraft({ ...draft, tone: e.target.value })}
                      className="control-select w-full py-2"
                    >
                      {TONE_OPTIONS.map((t) => (
                        <option key={t.value} value={t.value}>
                          {t.label}
                        </option>
                      ))}
                    </select>
                    <span className="text-[11px] text-ink-subtle">
                      Controls greeting phrasing and closing cadence across all 4 languages.
                    </span>
                  </div>

                  {/* Min COD INR */}
                  <div className="flex flex-col gap-1.5">
                    <label htmlFor="brand-min-cod" className="text-xs font-semibold text-ink">
                      Voice Escalation Min COD (INR)
                    </label>
                    <input
                      id="brand-min-cod"
                      type="number"
                      min={0}
                      step={50}
                      value={draft.voice_min_cod_inr}
                      onChange={(e) =>
                        setDraft({ ...draft, voice_min_cod_inr: Math.max(0, Number(e.target.value) || 0) })
                      }
                      className="control-input py-2 font-mono tabular-nums"
                    />
                    <span className="text-[11px] text-ink-subtle">
                      High-value attempt 2 shipments at or above this COD threshold queue outbound voice fallback.
                    </span>
                  </div>

                  {/* Allowed Actions */}
                  <div className="flex flex-col gap-2">
                    <div className="text-xs font-semibold text-ink">Allowed TMS Actions</div>
                    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                      {ALL_ACTIONS.map((action) => {
                        const checked = draft.allowed_actions.includes(action);
                        return (
                          <label
                            key={action}
                            className={`flex cursor-pointer items-center gap-2 rounded-control border px-3 py-2 text-xs transition-colors ${
                              checked
                                ? "border-accent-border bg-accent-soft/60 text-ink"
                                : "border-border bg-surface text-ink-muted hover:bg-surface-subtle"
                            }`}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleAction(action)}
                              data-testid={`action-${action}`}
                              className="h-3.5 w-3.5 rounded border-border-strong text-accent focus:ring-accent"
                            />
                            <span className="font-medium">{ACTION_LABELS[action] || action}</span>
                          </label>
                        );
                      })}
                    </div>
                  </div>

                  {/* Supported Languages */}
                  <div className="flex flex-col gap-2">
                    <div className="text-xs font-semibold text-ink">Supported Languages</div>
                    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                      {ALL_LANGUAGES.map((lang) => {
                        const checked = draft.languages.includes(lang);
                        return (
                          <label
                            key={lang}
                            className={`flex cursor-pointer items-center gap-2 rounded-control border px-3 py-2 text-xs transition-colors ${
                              checked
                                ? "border-accent-border bg-accent-soft/60 text-ink"
                                : "border-border bg-surface text-ink-muted hover:bg-surface-subtle"
                            }`}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleLanguage(lang)}
                              data-testid={`lang-${lang}`}
                              className="h-3.5 w-3.5 rounded border-border-strong text-accent focus:ring-accent"
                            />
                            <span className="font-medium">{LANGUAGE_LABELS[lang] || lang}</span>
                          </label>
                        );
                      })}
                    </div>
                  </div>

                  {/* Voice fallback toggle */}
                  <div className="flex items-start justify-between gap-4 rounded-control border border-border bg-surface-subtle p-3.5">
                    <div>
                      <div className="text-xs font-semibold text-ink">Voice Fallback Enabled</div>
                      <p className="mt-0.5 text-[11px] text-ink-subtle">
                        Allow automated outbound voice queue when WhatsApp reminder goes unanswered on attempt 2.
                      </p>
                    </div>
                    <label className="relative inline-flex cursor-pointer items-center">
                      <input
                        type="checkbox"
                        checked={draft.voice_fallback_enabled}
                        onChange={(e) => setDraft({ ...draft, voice_fallback_enabled: e.target.checked })}
                        data-testid="voice-fallback-toggle"
                        className="h-4 w-4 rounded border-border-strong text-accent focus:ring-accent"
                      />
                    </label>
                  </div>

                  {/* Locked guardrails */}
                  <div className="flex flex-col gap-1.5 rounded-control border border-border bg-surface-subtle p-3.5 text-xs">
                    <div className="flex items-center gap-1.5 font-semibold text-ink">
                      <LockKey size={14} weight="bold" className="text-ink-subtle" />
                      Hard Safety Guardrails (Locked)
                    </div>
                    <div className="flex items-center gap-1.5 text-[11px] text-ink-muted">
                      <CheckCircle size={12} weight="bold" className="text-emerald-600" />
                      Max reminders per NDR capped at <strong>1</strong> (anti-spam policy)
                    </div>
                    <div className="flex items-center gap-1.5 text-[11px] text-ink-muted">
                      <CheckCircle size={12} weight="bold" className="text-emerald-600" />
                      Discounts, cashback, and refund promises locked to <strong>false</strong>
                    </div>
                  </div>
                </div>

                {/* Live Policy Summary & Tone Preview footer pinned cleanly to bottom */}
                <div
                  data-testid="brand-policy-preview"
                  className="mt-auto rounded-card border border-border bg-surface-subtle p-4"
                >
                  <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                    <div className="text-xs font-semibold text-ink">Live Policy Summary &amp; Tone Preview</div>
                    <span className="rounded-control border border-border bg-surface px-2 py-0.5 font-mono text-[10px] font-medium text-ink-muted">
                      Tone: {TONE_OPTIONS.find((t) => t.value === draft.tone)?.label || draft.tone}
                    </span>
                  </div>

                  <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                    <div className="rounded-control border border-border bg-surface px-3 py-2">
                      <div className="text-[10px] uppercase tracking-wide text-ink-subtle">Active Actions</div>
                      <div className="mt-0.5 font-mono text-sm font-bold tabular-nums text-ink">
                        {draft.allowed_actions.length} / {ALL_ACTIONS.length}
                      </div>
                    </div>
                    <div className="rounded-control border border-border bg-surface px-3 py-2">
                      <div className="text-[10px] uppercase tracking-wide text-ink-subtle">Active Languages</div>
                      <div className="mt-0.5 font-mono text-sm font-bold tabular-nums text-ink">
                        {draft.languages.length} / {ALL_LANGUAGES.length}
                      </div>
                    </div>
                    <div className="rounded-control border border-border bg-surface px-3 py-2">
                      <div className="text-[10px] uppercase tracking-wide text-ink-subtle">Voice Min COD</div>
                      <div className="mt-0.5 font-mono text-sm font-bold tabular-nums text-ink">
                        {formatINRWhole(draft.voice_min_cod_inr)}
                      </div>
                    </div>
                    <div className="rounded-control border border-border bg-surface px-3 py-2">
                      <div className="text-[10px] uppercase tracking-wide text-ink-subtle">Voice Fallback</div>
                      <div className="mt-0.5 font-mono text-sm font-bold text-ink">
                        {draft.voice_fallback_enabled ? "Enabled" : "Off"}
                      </div>
                    </div>
                  </div>

                  <div className="mt-3 rounded-control border border-border bg-surface px-3.5 py-2.5 text-xs text-ink-muted">
                    <span className="mr-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                      Sample Opener:
                    </span>
                    <span className="text-ink">
                      {draft.tone === "friendly_casual"
                        ? `Hey! Quick update on your ${draft.brand} order. Delivery missed you today. Want to pick a better slot?`
                        : draft.tone === "concise_professional"
                          ? `Update for your ${draft.brand} order: delivery attempt failed. Reply with a valid slot or updated address.`
                          : draft.tone === "empathetic_care"
                            ? `Sorry we missed you with your ${draft.brand} order. Tell us what works best and we will sort it out.`
                            : draft.tone === "energetic_concise"
                              ? `Hi! Your ${draft.brand} order is waiting for a quick re-attempt. Pick a delivery slot to get it fast.`
                              : `Hello, we attempted to deliver your ${draft.brand} order today. Please share a convenient date and slot so we can reschedule.`}
                    </span>
                  </div>
                </div>
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
