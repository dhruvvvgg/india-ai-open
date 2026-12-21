export const ALL_REASONS = [
  "CUSTOMER_NOT_REACHABLE",
  "ADDRESS_ISSUE",
  "FUTURE_DELIVERY_REQUESTED",
  "COD_NOT_READY",
  "CUSTOMER_REFUSED",
] as const;

export const ALL_LANGUAGES = ["en", "hinglish", "hi", "ta"] as const;

export const ALL_CITIES = [
  "Bengaluru",
  "Chennai",
  "Coimbatore",
  "Delhi",
  "Hyderabad",
  "Jaipur",
  "Lucknow",
  "Mumbai",
  "Patna",
  "Pune",
] as const;

export const ALL_BRANDS = [
  "default",
  "The Souled Store",
  "Bombay Shaving Co",
  "boAt",
  "Lenskart Lite",
  "Sugar Cosmetics",
  "Snitch",
  "Wakefit",
  "Bewakoof",
  "Plum",
  "Mamaearth",
] as const;

export const ALL_ACTIONS = ["reattempt", "address_update", "prepaid", "rto"] as const;

export const TONE_OPTIONS = [
  { value: "warm_professional", label: "Warm Professional" },
  { value: "friendly_casual", label: "Friendly Casual" },
  { value: "concise_professional", label: "Concise Professional" },
  { value: "empathetic_care", label: "Empathetic Care" },
  { value: "energetic_concise", label: "Energetic Concise" },
] as const;

export const LANGUAGE_LABELS: Record<string, string> = {
  en: "English",
  hinglish: "Hinglish",
  hi: "Hindi (Devanagari)",
  ta: "Tamil (Script)",
};

export const LANGUAGE_SHORT: Record<string, string> = {
  en: "EN",
  hinglish: "HI-LATN",
  hi: "HI",
  ta: "TA",
};

export const REASON_LABELS: Record<string, string> = {
  CUSTOMER_NOT_REACHABLE: "Not Reachable",
  ADDRESS_ISSUE: "Address Issue",
  FUTURE_DELIVERY_REQUESTED: "Future Date",
  COD_NOT_READY: "COD Not Ready",
  CUSTOMER_REFUSED: "Refused",
};

export const STATUS_LABELS: Record<string, string> = {
  OPEN: "Open",
  RESOLVED: "Resolved",
  PENDING_CONFIRM: "Awaiting Confirm",
  AWAITING_CONFIRMATION: "Awaiting Confirm",
  RESCHEDULED: "Rescheduled",
  REATTEMPT_SCHEDULED: "Rescheduled",
  ADDRESS_UPDATED: "Address Updated",
  PREPAID_PENDING: "Prepaid Pending",
  RTO_CONFIRMED: "RTO Confirmed",
  OPTED_OUT: "Opted Out",
  NEEDS_OPS: "Needs Ops",
  ESCALATED: "Escalated",
  CLOSED: "Closed",
};

export const ACTION_LABELS: Record<string, string> = {
  reattempt: "Reattempt",
  address_update: "Address Update",
  prepaid: "Prepaid Switch",
  rto: "RTO Confirm",
  opt_out: "Opt Out",
  close_politely: "Close Politely",
  no_promise: "No Promise (Policy Guard)",
  no_reply: "No Reply (Reminder Cap)",
  redirect: "Off-Topic Redirect",
};

export function getISTDateParts(date: Date = new Date()): { year: number; month: number; day: number; weekday: number } {
  const iso = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(date);
  const [year, month, day] = iso.split("-").map(Number);
  const utcDay = new Date(Date.UTC(year, month - 1, day)).getUTCDay();
  return { year, month, day, weekday: utcDay };
}

export function getNextValidISTDateInfo(date: Date = new Date()): { isoDate: string; label: string } {
  const parts = getISTDateParts(date);
  const candidate = new Date(Date.UTC(parts.year, parts.month - 1, parts.day + 1));
  let offsetDays = 1;
  if (candidate.getUTCDay() === 0) {
    // Skip Sunday in IST
    candidate.setUTCDate(candidate.getUTCDate() + 1);
    offsetDays = 2;
  }
  const isoDate = candidate.toISOString().slice(0, 10);
  const dayLabel = new Intl.DateTimeFormat("en-IN", {
    timeZone: "UTC",
    weekday: "short",
    day: "2-digit",
    month: "short",
  }).format(candidate);
  const label = offsetDays === 1 ? `Tomorrow (${dayLabel})` : dayLabel;
  return { isoDate, label };
}

export function formatINR(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return "n/a";
  }
  const abs = Math.abs(value);
  const formatted = abs.toLocaleString("en-IN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
  return `${value < 0 ? "-" : ""}₹${formatted}`;
}

export function formatINRWhole(value: number | null | undefined): string {
  return formatINR(value, 0);
}

export function formatUSD(value: number | null | undefined, digits = 4): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return "n/a";
  }
  return `$${value.toFixed(digits)}`;
}

export function formatIST(iso: string | null | undefined): string {
  if (!iso) return "n/a";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return (
    d.toLocaleString("en-IN", {
      timeZone: "Asia/Kolkata",
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }) + " IST"
  );
}

export function formatAgeHours(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const diffMin = Math.max(0, Math.floor((Date.now() - d.getTime()) / 60000));
  if (diffMin < 60) return `${diffMin}m`;
  const hrs = Math.floor(diffMin / 60);
  if (hrs < 48) return `${hrs}h`;
  return `${Math.floor(hrs / 24)}d`;
}

export function extractPaymentLinks(text: string): string[] {
  const regex = /https?:\/\/[^\s)>,]+/g;
  const matches = text.match(regex) || [];
  return matches.filter(
    (url) =>
      url.toLowerCase().includes("pay") ||
      url.toLowerCase().includes("upi") ||
      url.toLowerCase().includes("dlv") ||
      url.toLowerCase().includes("cloudfront")
  );
}

export function maskPhone(phone: string | null | undefined): string {
  if (!phone) return "xxxxxxxxxx";
  const digits = phone.replace(/\D/g, "");
  if (digits.length < 4) return "****";
  return `${"x".repeat(Math.max(4, digits.length - 4))}${digits.slice(-4)}`;
}

export function maskName(name: string | null | undefined): string {
  if (!name) return "Customer";
  const parts = name.trim().split(/\s+/);
  return parts.map((p) => (p.length <= 1 ? p : `${p[0]}${"*".repeat(Math.min(4, p.length - 1))}`)).join(" ");
}
