import type { Config } from "tailwindcss";

const config: Config = {
  darkMode: "class",
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ["Inter", "system-ui", "-apple-system", "BlinkMacSystemFont", "Segoe UI", "sans-serif"],
        mono: ["JetBrains Mono", "ui-monospace", "SFMono-Regular", "Menlo", "Monaco", "Consolas", "monospace"],
      },
      colors: {
        canvas: "var(--canvas)",
        surface: "var(--surface)",
        "surface-subtle": "var(--surface-subtle)",
        "surface-elevated": "var(--surface-elevated)",
        border: "var(--border)",
        "border-strong": "var(--border-strong)",
        ink: "var(--ink)",
        "ink-muted": "var(--ink-muted)",
        "ink-subtle": "var(--ink-subtle)",
        accent: {
          DEFAULT: "#1D4ED8",
          hover: "#1E40AF",
          soft: "var(--accent-soft)",
          border: "var(--accent-border)",
          text: "var(--accent-text)",
        },
        wa: {
          bubble: "var(--wa-bubble)",
          "bubble-border": "var(--wa-bubble-border)",
          in: "var(--wa-in)",
          bg: "var(--wa-bg)",
          green: "#059669",
        },
        sla: {
          amber: "#D97706",
          "amber-bg": "var(--sla-amber-bg)",
          "amber-border": "var(--sla-amber-border)",
          red: "#DC2626",
          "red-bg": "var(--sla-red-bg)",
          "red-border": "var(--sla-red-border)",
        },
      },
    },
  },
  plugins: [],
};

export default config;
