import type { Config } from "tailwindcss";

const config: Config = {
  darkMode: "class",
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: [
          "Inter",
          "Noto Sans Devanagari",
          "Noto Sans Tamil",
          "system-ui",
          "-apple-system",
          "BlinkMacSystemFont",
          "Segoe UI",
          "sans-serif",
        ],
        mono: ["JetBrains Mono", "ui-monospace", "SFMono-Regular", "Menlo", "Monaco", "Consolas", "monospace"],
      },
      borderRadius: {
        control: "8px",
        card: "12px",
        pop: "12px",
      },
      colors: {
        canvas: "var(--paper)",
        paper: "var(--paper)",
        surface: "var(--surface)",
        "surface-subtle": "var(--fill-3)",
        "surface-elevated": "var(--raised)",
        sidebar: "var(--sidebar)",
        control: "var(--control)",
        border: "var(--rule)",
        "border-strong": "var(--rule-strong)",
        rule: "var(--rule)",
        "rule-strong": "var(--rule-strong)",
        ink: "var(--ink)",
        "ink-muted": "var(--ink-2)",
        "ink-subtle": "var(--ink-3)",
        "ink-4": "var(--ink-4)",
        fill: "var(--fill)",
        "fill-2": "var(--fill-2)",
        "fill-3": "var(--fill-3)",
        accent: {
          DEFAULT: "var(--accent)",
          hover: "var(--accent-hover)",
          soft: "var(--accent-soft)",
          border: "var(--accent-border)",
          text: "var(--accent-text)",
          on: "var(--on-accent)",
        },
        good: "var(--good)",
        warn: "var(--scenario)",
        risk: "var(--risk)",
        focus: "var(--focus)",
        wa: {
          bubble: "var(--wa-bubble)",
          "bubble-border": "var(--wa-bubble-border)",
          in: "var(--wa-in)",
          bg: "var(--wa-bg)",
          green: "var(--good)",
        },
        sla: {
          amber: "var(--scenario)",
          "amber-bg": "var(--sla-amber-bg)",
          "amber-border": "var(--sla-amber-border)",
          red: "var(--risk)",
          "red-bg": "var(--sla-red-bg)",
          "red-border": "var(--sla-red-border)",
        },
      },
    },
  },
  plugins: [],
};

export default config;
