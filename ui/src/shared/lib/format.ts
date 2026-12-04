import { CONNECTOR_META } from "../api/connectors";
import { ConnectorKey, ConnectorSummary } from "../api/types";

export function formatDateTime(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function timeAgo(iso: string, now: number = Date.now()): string {
  const seconds = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  if (Number.isNaN(seconds)) return iso;
  if (seconds < 60) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  return `${Math.round(hours / 24)} d ago`;
}

export const sourceLabel = (key: string): string => (key in CONNECTOR_META ? CONNECTOR_META[key as ConnectorKey].label : key);

/** "1 node", "0 relationships", "3 policies": the count and the word, singular only for exactly one. */
export function plural(n: number, one: string, many: string = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** The least recent `last_read_at` among the enabled connectors: the one most overdue for a fresh read. `null` if
 * nothing is enabled, or if any enabled connector has never recorded a read (an older configuration). */
export function oldestLastRead(connectors: Record<string, ConnectorSummary>): string | null {
  const times = Object.values(connectors).filter((c) => c.enabled).map((c) => c.last_read_at ?? null);
  if (times.length === 0 || times.some((t) => !t)) return null;
  return times.reduce((oldest, t) => (t! < oldest! ? t : oldest))!;
}
