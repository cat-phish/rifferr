export function runDuration(start?: string | null, end?: string | null, now = Date.now()): string {
  if (!start) return "";
  const ms = (end ? Date.parse(end) : now) - Date.parse(start);
  if (!Number.isFinite(ms) || ms < 0) return "";
  const s = Math.round(ms / 1000);
  if (s < 60) return `${String(s)} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${String(m)} min ${String(s % 60)} s`;
  return `${String(Math.floor(m / 60))} h ${String(m % 60)} min`;
}

export function time(ts?: string | null): string {
  return ts ? new Date(ts).toLocaleString() : "";
}

export function clock(ts: string): string {
  return new Date(ts).toLocaleTimeString();
}

export function minutesSeconds(length?: number | null): string {
  if (length === null || length === undefined) return "";
  const s = Math.round(length);
  return `${String(Math.floor(s / 60))}:${String(s % 60).padStart(2, "0")}`;
}

/** Seconds as `m:ss`, or `h:mm:ss` from an hour (TAG-GRID-16). */
export function trackDuration(seconds: number): string {
  const total = Math.round(seconds);
  const hours = Math.floor(total / 3600);
  return hours > 0
    ? `${String(hours)}:${minutesSeconds(total % 3600).padStart(5, "0")}`
    : minutesSeconds(total);
}

export function totalRuntime(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const mins = Math.floor((total % 3600) / 60);
  if (days > 0) return `${String(days)}d ${String(hours)}h`;
  if (hours > 0) return `${String(hours)}h ${String(mins)}m`;
  return `${String(mins)}m`;
}

/** File sizes in decimal units (1 KB = 1000 bytes). */
export function bytesLabel(n: number | null | undefined): string {
  if (n === null || n === undefined) return "";
  if (n < 1000) return `${String(n)} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = n / 1000;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return `${value.toFixed(1)} ${units[unit] ?? "TB"}`;
}

/** Field equality with ordered lists and a single representation for absent values. */
export function sameValue(a: FieldValue | undefined, b: FieldValue | undefined): boolean {
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((v, i) => v === b[i]);
  }
  return (a ?? null) === (b ?? null);
}

export type FieldValue = boolean | number | string | string[] | null;

/** `main.yaml#final-move` as the UI names it: "final-move in main.yaml" (LIBRARY-HUB-19). */
export function moveWithRules(value: string): string {
  const [file = "", step = ""] = value.split("#");
  return `${step} in ${file}`;
}
