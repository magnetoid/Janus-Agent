import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/** Relative time from a Unix epoch timestamp (seconds). */
export function timeAgo(ts: number): string {
  const delta = Date.now() / 1000 - ts;
  if (delta < 60) return "just now";
  if (delta < 3600) return `${Math.floor(delta / 60)}m ago`;
  if (delta < 86400) return `${Math.floor(delta / 3600)}h ago`;
  if (delta < 172800) return "yesterday";
  return `${Math.floor(delta / 86400)}d ago`;
}

/** Relative time from an ISO-8601 timestamp string. */
export function isoTimeAgo(iso: string): string {
  const delta = (Date.now() - new Date(iso).getTime()) / 1000;
  if (delta < 0 || Number.isNaN(delta)) return "unknown";
  if (delta < 60) return "just now";
  if (delta < 3600) return `${Math.floor(delta / 60)}m ago`;
  if (delta < 86400) return `${Math.floor(delta / 3600)}h ago`;
  return `${Math.floor(delta / 86400)}d ago`;
}

/** The readable part of a failed request. `fetchJSON` throws
 * "<status>: <body>"; when the body is FastAPI's `{"detail": "…"}`, the
 * detail is what the user needs to read. */
export function errorMessage(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error);
  const body = message.replace(/^\d{3}: /, "");
  try {
    const detail: unknown = (JSON.parse(body) as { detail?: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) return detail;
  } catch {
    // Not JSON: the message is already plain text.
  }
  return message;
}

/** Time until an ISO-8601 timestamp, for things scheduled ahead. A time
 * already reached, or less than a minute away, is "due now". */
export function isoTimeUntil(iso: string): string {
  const delta = (new Date(iso).getTime() - Date.now()) / 1000;
  if (Number.isNaN(delta)) return "unknown";
  if (delta < 60) return "due now";
  if (delta < 3600) return `in ${Math.floor(delta / 60)}m`;
  if (delta < 86400) return `in ${Math.floor(delta / 3600)}h`;
  if (delta < 172800) return "tomorrow";
  return `in ${Math.floor(delta / 86400)}d`;
}
