// SPDX-License-Identifier: MIT
/**
 * Water → Soil's shaping (screens section 3.4, parity SO-01 to SO-03), kept apart from the components so each rule is
 * tested on its own: each probe zone's metric keys from its target row, the newest reading of each with its time, whether
 * the probe answers, is silent or has not reported, and where the moisture sits against the zone's range. A probe that has
 * not reported is said so and never drawn or counted as zero. A reading that the registry marks as wrong, or that has been
 * the same for the whole window, is not trusted (#2197): it is not shown, and the page's answer leaves it out.
 */
import { formatNumber, formatValue } from "../../lib/format";
import type { MetricDef, Series, SoilTarget } from "../../lib/operator-api";

/** A probe that has not answered for this long is silent (the soil_sensor_offline rule's own horizon, screens section 3.4). */
export const SILENT_AFTER_S = 2 * 3600;
/** The chart's window and the window that says whether a probe has reported at all. */
export const SOIL_WINDOW_S = 7 * 86_400;
/** The window the "now" values are read from, at minute resolution. */
export const SOIL_NOW_S = 3 * 3600;

export type SoilMeasure = "moisture" | "ec" | "temp" | "ph" | "salinity" | "tds";
/** Each measure's words, in the order a zone shows them. */
export const SOIL_MEASURES: readonly { readonly measure: SoilMeasure; readonly label: string }[] = [
  { measure: "moisture", label: "Moisture" }, { measure: "ec", label: "Conductivity" }, { measure: "temp", label: "Temperature" },
  { measure: "ph", label: "pH" }, { measure: "salinity", label: "Salinity (reference)" }, { measure: "tds", label: "TDS (reference)" },
];

/** The wall names displayed for the two active probe identities. */
export function zoneLabel(zone: string): string {
  if (zone === "south_1") return "South Wall";
  if (zone === "west") return "West Wall";
  return zone.split("_").map((part, index) => (index === 0 ? part.charAt(0).toUpperCase() + part.slice(1) : part)).join(" ");
}

/**
 * The metric keys of a zone's probe, from its target row's probe column (`soil_moisture_south_1`): the moisture column and
 * its other measurement columns, each kept only when the registry (API-03) serves it, since API-04 refuses a key
 * it does not know. A measure the probe does not have is absent, not unknown.
 */
export function soilKeys(target: Pick<SoilTarget, "probe">, registry: readonly Pick<MetricDef, "key">[]): Partial<Record<SoilMeasure, string>> {
  const probe = target.probe;
  if (!probe || !probe.includes("moisture")) return {};
  const served = new Set(registry.map((metric) => metric.key));
  const keys: Partial<Record<SoilMeasure, string>> = {};
  for (const { measure } of SOIL_MEASURES) {
    const key = `climate.${probe.replace("moisture", measure)}`;
    if (served.has(key)) keys[measure] = key;
  }
  return keys;
}

/** The newest measured bucket of `key`: its average and when that bucket ended (epoch s, never after `now`); null with none. */
export function newestReading(series: Series | null | undefined, key: string | undefined, now: number): { readonly value: number; readonly at: number } | null {
  const values = key ? series?.series[key]?.avg : undefined;
  if (!series || !values) return null;
  for (let index = values.length - 1; index >= 0; index -= 1) {
    const value = values[index];
    const start = series.t[index];
    if (typeof value === "number" && Number.isFinite(value) && Number.isFinite(start)) return { value, at: Math.min(start + series.bucket_s, now) };
  }
  return null;
}

/** The one value `key` has read for the whole week, across at least six of its seven days; null when its readings differ. */
export function stuckAt(week: Series | null | undefined, key: string | undefined): number | null {
  const column = key ? week?.series[key] : undefined;
  if (!week || !column) return null;
  const read = week.t.flatMap((at, index) => (typeof column.min[index] === "number" ? [{ at, low: column.min[index], high: column.max[index] }] : []));
  if (!read.length || read[read.length - 1].at - read[0].at < SOIL_WINDOW_S - 86_400) return null;
  const value = read[0].low;
  return read.every(({ low, high }) => low === value && high === value) ? value : null;
}

/** A reading in its unit; conductivity in whole µS/cm, never a decimal (design review C3). */
export function soilValue(value: number, unit: string): string {
  if (unit === "raw") return formatNumber(value, 0);
  return unit === "µS/cm" || unit === "uS/cm" ? `${formatNumber(value, 0)}\u00a0µS/cm` : formatValue(value, unit);
}

/**
 * Whether a reading shows its own age (design review C3): only when it is older than the zone's moisture reading, which
 * the card's one line ("The probe last answered …") already times, by more than one five-minute bucket.
 */
export const readingOlder = (at: number, cardAt: number | null): boolean => cardAt !== null && cardAt - at > 5 * 60;

export type ProbeState = "reporting" | "silent" | "never" | "unknown" | "untrusted";
/**
 * Whether the probe answers: "reporting" with a reading inside 2 hours; "silent" with an older one inside the 7 days;
 * "never" when the probe has no moisture key or no reading in 7 days; "unknown" while the reads have not answered;
 * "untrusted" when it reads but its moisture is not to be believed.
 */
export function probeState(lastAt: number | null, now: number, loaded: boolean, hasKey: boolean, trusted = true): ProbeState {
  if (!hasKey) return "never";
  if (lastAt === null) return loaded ? "never" : "unknown";
  if (!trusted) return "untrusted";
  return now - lastAt > SILENT_AFTER_S ? "silent" : "reporting";
}

export type RangeRelation = { readonly status: "ok" | "warn" | "critical" | "neutral"; readonly text: string };
const pct = (value: number) => formatValue(value, "%");
/**
 * Where moisture sits against the zone's range: below wilt (critical), below min or above max (warn, with by how much),
 * or in range. A silent probe's last reading is said as such with no verdict; a probe that has not reported reads "No
 * reading", never in range by default; one that is not trusted gets no verdict.
 */
export function rangeRelation(moisture: number | null, target: Pick<SoilTarget, "wilt_pct" | "min_pct" | "max_pct">, state: ProbeState): RangeRelation {
  if (moisture === null || state === "never" || state === "unknown") return { status: "neutral", text: "No reading" };
  if (state === "untrusted") return { status: "neutral", text: "Not trusted" };
  const where: RangeRelation = moisture < target.wilt_pct ? { status: "critical", text: `below wilt by ${pct(target.wilt_pct - moisture)}` }
    : moisture < target.min_pct ? { status: "warn", text: `${pct(target.min_pct - moisture)} below the range` }
    : moisture > target.max_pct ? { status: "warn", text: `${pct(moisture - target.max_pct)} above the range` }
    : { status: "ok", text: "in range" };
  if (state === "silent") return { status: "neutral", text: `Last reading ${where.text}` };
  return { status: where.status, text: `${where.text.charAt(0).toUpperCase()}${where.text.slice(1)}` };
}

/** The probe's state in words: when it last answered, or that it has not; before that, why it is not trusted (`stuck` from `stuckAt`). */
export function probeWords(state: ProbeState, lastAt: number | null, ago: (seconds: number) => string, now: number, stuck: number | null = null): string {
  if (state === "unknown") return "Checking the probe";
  if (state === "never" || lastAt === null) return "This probe has not reported in the last 7 days.";
  const age = ago(Math.max(0, now - lastAt));
  const answered = `The probe last answered ${age}.`;
  if (state === "untrusted") return `${stuck === null ? "Its moisture reading is not trusted." : `Stuck at ${pct(stuck)} for 7 days: not trusted.`} ${answered}`;
  return state === "silent" ? `Silent: the probe last answered ${age}, over 2 hours ago.` : answered;
}

/** The status line's summary for the page: "3 probe zones · 1 reporting · 1 outside its range". */
export function soilSummary(zones: readonly { readonly state: ProbeState; readonly relation: RangeRelation }[]): string | null {
  if (!zones.length) return null;
  const reporting = zones.filter((zone) => zone.state === "reporting").length;
  const outside = zones.filter((zone) => zone.state === "reporting" && (zone.relation.status === "warn" || zone.relation.status === "critical")).length;
  const untrusted = zones.filter((zone) => zone.state === "untrusted").length;
  const parts = [`${zones.length} probe ${zones.length === 1 ? "zone" : "zones"}`, `${reporting} reporting`];
  if (outside) parts.push(`${outside} outside ${outside === 1 ? "its" : "their"} range`);
  if (untrusted) parts.push(`${untrusted} not trusted`);
  return parts.join(" · ");
}

const andNames = (names: readonly string[]): string => (names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`);
const verb = (names: readonly string[], one: string, many: string) => `${andNames(names)} ${names.length === 1 ? one : many}`;

/**
 * Soil's answer, its first block (design review A4): where each zone's moisture sits against its range, in one or two
 * sentences: "South Wall and West Wall are below their moisture range.", "Every zone is in its range.", with a probe
 * that has gone silent or never reported said apart, and one that is not trusted left out. Null until a zone has reported
 * its state.
 */
export function soilAnswer(zones: readonly { readonly zone: string; readonly state: ProbeState; readonly relation: RangeRelation }[]): string | null {
  const known = zones.filter((zone) => zone.state !== "unknown" && zone.state !== "untrusted");
  if (!known.length) return zones.some((zone) => zone.state === "untrusted") ? "No moisture reading can be trusted now." : null;
  const named = (test: (zone: (typeof zones)[number]) => boolean) => known.filter(test).map((zone) => zoneLabel(zone.zone));
  const reporting = (zone: (typeof zones)[number]) => zone.state === "reporting";
  const wilt = named((zone) => reporting(zone) && zone.relation.status === "critical");
  const below = named((zone) => reporting(zone) && zone.relation.status === "warn" && zone.relation.text.includes("below"));
  const above = named((zone) => reporting(zone) && zone.relation.status === "warn" && zone.relation.text.includes("above"));
  const inRange = named((zone) => reporting(zone) && zone.relation.status === "ok");
  const silent = named((zone) => zone.state === "silent");
  const never = named((zone) => zone.state === "never");
  const parts: string[] = [];
  if (inRange.length && inRange.length === known.length) parts.push(known.length === 1 ? `${inRange[0]} is in its moisture range.` : "Every zone is in its moisture range.");
  else {
    if (wilt.length) parts.push(`${verb(wilt, "is", "are")} below wilt.`);
    if (below.length) parts.push(`${verb(below, "is", "are")} below ${below.length === 1 ? "its" : "their"} moisture range.`);
    if (above.length) parts.push(`${verb(above, "is", "are")} above ${above.length === 1 ? "its" : "their"} moisture range.`);
    if (inRange.length) parts.push(`${verb(inRange, "is", "are")} in range.`);
  }
  if (silent.length) parts.push(`${verb(silent, "has", "have")} not answered for over 2 hours.`);
  if (never.length) parts.push(`${verb(never, "has", "have")} not reported in 7 days.`);
  return parts.join(" ");
}

/** The moisture column for the chart: the bucket starts and their averages; null stays null, never zero. */
export function moistureLine(series: Series | null | undefined, key: string | undefined): { readonly t: readonly number[]; readonly values: readonly (number | null)[] } | null {
  const column = key ? series?.series[key] : undefined;
  if (!series || !column) return null;
  return { t: series.t, values: column.avg.map((value) => (typeof value === "number" && Number.isFinite(value) ? value : null)) };
}
