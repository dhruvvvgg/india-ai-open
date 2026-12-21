"use client";

import React, { createContext, useCallback, useContext, useState } from "react";
import { CheckCircle, Info, WarningCircle, X } from "@phosphor-icons/react";

type ToastKind = "success" | "error" | "info";

interface ToastItem {
  id: number;
  kind: ToastKind;
  message: string;
}

interface ToastContextValue {
  pushToast: (kind: ToastKind, message: string) => void;
}

const ToastContext = createContext<ToastContextValue>({
  pushToast: () => {},
});

let nextId = 1;

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);

  const pushToast = useCallback((kind: ToastKind, message: string) => {
    const id = nextId++;
    setItems((prev) => [...prev.slice(-3), { id, kind, message }]);
    window.setTimeout(() => {
      setItems((prev) => prev.filter((item) => item.id !== id));
    }, 4000);
  }, []);

  const dismiss = (id: number) => {
    setItems((prev) => prev.filter((item) => item.id !== id));
  };

  return (
    <ToastContext.Provider value={{ pushToast }}>
      {children}
      <div
        aria-live="polite"
        className="pointer-events-none fixed bottom-4 right-4 z-[100] flex w-full max-w-sm flex-col gap-2 px-4 sm:px-0"
      >
        {items.map((item) => {
          const borderClass =
            item.kind === "success"
              ? "border-emerald-300 dark:border-emerald-700"
              : item.kind === "error"
                ? "border-red-300 dark:border-red-700"
                : "border-border-strong";
          return (
            <div
              key={item.id}
              role="status"
              className={`pointer-events-auto flex items-start gap-2.5 rounded-lg border bg-surface px-3.5 py-2.5 text-xs text-ink shadow-md ${borderClass}`}
            >
              {item.kind === "success" && (
                <CheckCircle size={16} weight="bold" className="mt-0.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
              )}
              {item.kind === "error" && (
                <WarningCircle size={16} weight="bold" className="mt-0.5 shrink-0 text-red-600 dark:text-red-400" />
              )}
              {item.kind === "info" && (
                <Info size={16} weight="bold" className="mt-0.5 shrink-0 text-accent-text" />
              )}
              <span className="flex-1 leading-relaxed">{item.message}</span>
              <button
                type="button"
                onClick={() => dismiss(item.id)}
                className="text-ink-subtle hover:text-ink"
                aria-label="Dismiss notification"
              >
                <X size={14} />
              </button>
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast() {
  return useContext(ToastContext);
}
