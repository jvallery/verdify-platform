// SPDX-License-Identifier: MIT
/** Text stays text in spreadsheets; finite numbers (including negatives) stay numeric. RFC 4180 quoting follows. */
export function csvCell(value: number | string | null | undefined): string {
  if (typeof value === "number") return Number.isFinite(value) ? String(value) : "";
  const text = value ?? "";
  const safe = /^[=+\-@\t\r]/.test(text) ? `'${text}` : text;
  return /[",\r\n]/.test(safe) ? `"${safe.replaceAll('"', '""')}"` : safe;
}
