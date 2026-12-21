"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  ChartBar,
  ChatCircleText,
  Database,
  Moon,
  SlidersHorizontal,
  SquaresFour,
  Sun,
  Truck,
} from "@phosphor-icons/react";
import { api } from "@/lib/api";
import type { HealthResponse } from "@/lib/types";
import { useTheme } from "./ThemeProvider";

const NAV_ITEMS = [
  { href: "/", label: "Control Tower", mobileLabel: "Tower", icon: SquaresFour },
  { href: "/chat/", label: "Chat & Voice", mobileLabel: "Chat", icon: ChatCircleText },
  { href: "/brands/", label: "Brand Policy", mobileLabel: "Brands", icon: SlidersHorizontal },
  { href: "/analytics/", label: "Eval & Economics", mobileLabel: "Eval", icon: ChartBar },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { theme, toggleTheme } = useTheme();
  const [health, setHealth] = useState<HealthResponse | null>(null);

  useEffect(() => {
    let active = true;
    api
      .health()
      .then((res) => {
        if (active) setHealth(res);
      })
      .catch(() => {
        if (active) setHealth(null);
      });
    return () => {
      active = false;
    };
  }, []);

  const isActive = (href: string) => {
    const cleanPath = (pathname || "/").replace(/\/+$/, "") || "/";
    const cleanHref = href.replace(/\/+$/, "") || "/";
    return cleanPath === cleanHref;
  };

  return (
    <div className="flex min-h-screen flex-col bg-canvas text-ink">
      <header className="sticky top-0 z-40 border-b border-border bg-surface">
        <div className="mx-auto flex h-14 max-w-[1600px] items-center justify-between gap-3 px-4">
          <div className="flex min-w-0 items-center gap-4">
            <Link href="/" className="flex shrink-0 items-center gap-2.5">
              <div className="flex h-8 w-8 items-center justify-center rounded-md bg-accent text-white">
                <Truck size={18} weight="bold" />
              </div>
              <div className="leading-tight">
                <div className="text-sm font-semibold tracking-tight text-ink">Dellivery</div>
                <div className="font-mono text-[10px] font-medium uppercase tracking-wider text-ink-subtle">
                  NDR Rescue Ops
                </div>
              </div>
            </Link>

            <nav aria-label="Primary navigation" className="hidden items-center gap-1 md:flex">
              {NAV_ITEMS.map((item) => {
                const Icon = item.icon;
                const active = isActive(item.href);
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors ${
                      active
                        ? "bg-accent-soft text-accent-text border border-accent-border"
                        : "border border-transparent text-ink-muted hover:bg-surface-subtle hover:text-ink"
                    }`}
                  >
                    <Icon size={15} weight={active ? "bold" : "regular"} />
                    {item.label}
                  </Link>
                );
              })}
            </nav>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            {health && (
              <div className="hidden items-center gap-1.5 rounded-md border border-border bg-surface-subtle px-2.5 py-1 font-mono text-[10px] text-ink-muted sm:inline-flex">
                <Database size={12} className="text-ink-subtle" />
                <span>{(health.db_dialect || "db").toUpperCase()}</span>
                <span className="text-border-strong">|</span>
                <span>{health.openai_configured ? health.primary_model || "OPENAI" : "DETERMINISTIC"}</span>
                {health.is_ephemeral_db && (
                  <>
                    <span className="text-border-strong">|</span>
                    <span className="font-semibold text-amber-700 dark:text-amber-400">EPHEMERAL</span>
                  </>
                )}
              </div>
            )}

            <button
              type="button"
              onClick={toggleTheme}
              aria-label={theme === "light" ? "Switch to dark theme" : "Switch to light theme"}
              className="inline-flex h-8 w-8 items-center justify-center rounded-md border border-border bg-surface text-ink transition-colors hover:bg-surface-subtle"
              title={theme === "light" ? "Dark mode" : "Light mode"}
            >
              {theme === "light" ? <Moon size={16} /> : <Sun size={16} />}
            </button>
          </div>
        </div>

        {/* Mobile navigation row fitting all 4 routes cleanly inside 390px */}
        <nav
          aria-label="Mobile navigation"
          className="grid grid-cols-4 gap-1 border-t border-border bg-surface px-2 py-1.5 md:hidden"
        >
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = isActive(item.href);
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`inline-flex items-center justify-center gap-1 rounded-md px-2 py-1.5 text-[11px] font-medium ${
                  active
                    ? "bg-accent-soft text-accent-text border border-accent-border"
                    : "border border-transparent text-ink-muted hover:bg-surface-subtle"
                }`}
              >
                <Icon size={14} weight={active ? "bold" : "regular"} />
                {item.mobileLabel}
              </Link>
            );
          })}
        </nav>
      </header>

      <main className="mx-auto w-full max-w-[1600px] flex-1 px-4 py-4">{children}</main>
    </div>
  );
}
