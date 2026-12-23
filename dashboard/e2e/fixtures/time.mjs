// SPDX-License-Identifier: MIT
/**
 * The fixtures' clock: America/Denver's wall time from its offset, by arithmetic. A fixture world holds some hundred
 * times and the fixture API builds a world for every request, so `Intl` is asked only for the offset, once per hour.
 */
export const ZONE = "America/Denver";
const HOUR = 3_600_000;
const WALL = new Intl.DateTimeFormat("en-US", { timeZone: ZONE, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric", hour: "numeric" });
const WEEKDAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
const offsets = new Map();
/** America/Denver's offset from UTC at an instant, in ms. It changes on whole hours only, so one answer holds for its hour. */
export function offsetAt(ms) {
  const hour = Math.floor(ms / HOUR) * HOUR;
  let offset = offsets.get(hour);
  if (offset === undefined) {
    const part = Object.fromEntries(WALL.formatToParts(hour).map(({ type, value }) => [type, Number(value)]));
    offset = Date.UTC(part.year, part.month - 1, part.day, part.hour) - hour;
    offsets.set(hour, offset);
  }
  return offset;
}
export const iso = (ms) => new Date(ms).toISOString();
/** America/Denver wall-clock parts of an instant. */
export function local(ms) {
  const wall = new Date(ms + offsetAt(ms));
  return { date: wall.toISOString().slice(0, 10), hour: wall.getUTCHours(), minute: wall.getUTCMinutes(), weekday: WEEKDAYS[wall.getUTCDay()] };
}
export const addDays = (date, days) => {
  const [year, month, day] = date.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, day + days)).toISOString().slice(0, 10);
};
/** The instant of a local wall time on a local date; a missing or repeated hour resolves as the clock reads it. */
export function localInstant(date, hhmm = "00:00") {
  const [year, month, day] = date.split("-").map(Number);
  const [hour, minute] = hhmm.split(":").map(Number);
  const wall = Date.UTC(year, month - 1, day, hour, minute);
  let instant = wall + 7 * HOUR;
  for (let pass = 0; pass < 3; pass += 1) instant = wall - offsetAt(instant);
  return instant;
}
