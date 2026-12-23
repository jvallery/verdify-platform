// SPDX-License-Identifier: MIT
/**
 * The fixtures' worlds are cheap to build: their clock is arithmetic (e2e/fixtures/time.mjs) and their setting rows and
 * metrics are copied by hand (e2e/fixtures/world.mjs). These hold the clock against `Intl` where it could go wrong, and
 * the copies against a change that reaches the next world.
 */
import { expect, test } from "vitest";
import { buildWorld } from "../../e2e/fixtures/index.mjs";
import { addDays, local, localInstant } from "../../e2e/fixtures/time.mjs";

const MINUTE = 60_000;
const DENVER = new Intl.DateTimeFormat("en-US", { timeZone: "America/Denver", hourCycle: "h23", weekday: "short", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
function read(ms: number) {
  const part = Object.fromEntries(DENVER.formatToParts(ms).map(({ type, value }) => [type, value]));
  return { date: `${part.year}-${part.month}-${part.day}`, hour: Number(part.hour), minute: Number(part.minute), weekday: part.weekday.toLowerCase() };
}

// The local 02:00 of both clock changes in 2026 and 2027, and the midnights after a month, a year and a leap day.
test.each([
  "2026-03-08T09:00Z", "2026-11-01T08:00Z", "2027-03-14T09:00Z", "2027-11-07T08:00Z", "2026-12-01T07:00Z", "2027-01-01T07:00Z", "2028-03-01T07:00Z",
])("the fixtures' clock reads America/Denver as Intl does around %s", (turn) => {
  for (let step = -26 * 4; step <= 26 * 4; step += 1) {
    for (const ms of [-1, 0, 1]) {
      const at = Date.parse(turn) + step * 15 * MINUTE + ms;
      const now = local(at);
      expect(now, new Date(at).toISOString()).toEqual(read(at));
      // The way back finds the same minute, but for the first pass of a repeated hour: that reads as the second one.
      const back = localInstant(now.date, `${now.hour}:${now.minute}`);
      expect([0, 60 * MINUTE], new Date(at).toISOString()).toContain(back - Math.floor(at / MINUTE) * MINUTE);
      expect(local(back)).toEqual(now);
    }
  }
});

test("a missing and a repeated local time, and days across a month's end and a leap day", () => {
  expect(new Date(localInstant("2026-03-08", "02:30")).toISOString()).toBe("2026-03-08T08:30:00.000Z");
  expect(new Date(localInstant("2026-11-01", "01:30")).toISOString()).toBe("2026-11-01T08:30:00.000Z");
  expect([addDays("2026-12-31", 1), addDays("2027-03-01", -1), addDays("2028-02-28", 1), addDays("2026-03-07", 2)]).toEqual(["2027-01-01", "2027-02-28", "2028-02-29", "2026-03-09"]);
});

test("what is changed in one world does not reach the next", () => {
  const options = { now: Date.parse("2026-11-02T17:42:00Z") };
  const before = structuredClone(buildWorld("in-band", options).settings);
  const world = buildWorld("in-band", options);
  for (const rows of [world.settings, world.metrics]) for (const row of rows) for (const key of Object.keys(row)) {
    if (row[key] !== null && typeof row[key] === "object") for (const inner of Object.keys(row[key])) row[key][inner] = "changed";
    row[key] = "changed";
  }
  const next = buildWorld("in-band", options);
  expect(next.settings).toEqual(before);
  expect(JSON.stringify(next.metrics)).not.toContain("changed");
});
