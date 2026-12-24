// @vitest-environment jsdom
// SPDX-License-Identifier: MIT
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import type { WateringNeed } from "../../lib/operator-api";
import { text } from "../test-render";
import { WateringNeedPanel, morningNotes, needSentence } from "./need";

afterEach(cleanup);
const SOUTH = "soil_moisture_south_1";
const need = (changes: Partial<WateringNeed> = {}): WateringNeed => ({
  status: "needs", runs_needed: 2, runs_scheduled: 4, target_low_pct: 40, target_high_pct: 60,
  probes: [{ probe: SOUTH, status: "needs", runs_needed: 2, morning_pct: 43.1 }],
  runs: [{ started_at: "2026-11-02T14:00:00Z", gal: 38, readings: [{ probe: SOUTH, status: "measured", before_pct: 42, hour_pct: 47.2, after_pct: 46, rise_pct: 4, fall_pct_per_day: 0.94 }] }],
  ...changes,
});
const facts = () => [...document.querySelectorAll("dl > div")].map((row) => text(row));

test("the need and the schedule stand side by side, with the readings behind them", () => {
  render(<WateringNeedPanel need={need()} />);
  expect(facts()).toEqual(["Needed2 runs a week", "Scheduled4 runs a week", "South Wall at 06:0043.1%"]);
  expect(screen.getByText("The schedule waters more often than the pots need.")).toBeTruthy();
  expect(screen.getByText(/It changes no schedule/)).toBeTruthy();
  const row = text(document.querySelector("tbody tr"));
  for (const part of ["South Wall", "38", "42.0", "47.2", "46.0", "4.0", "0.94", "Measured"]) expect(row).toContain(part);
});

test("without a usable reading it says so, and never 0", () => {
  render(<WateringNeedPanel need={need({ status: "not_measured", runs_needed: null, runs: [], probes: [{ probe: SOUTH, status: "not_measured", runs_needed: null, morning_pct: null }] })} />);
  expect(facts()).toEqual(["NeededNot measured", "Scheduled4 runs a week", "South Wall at 06:00—"]);
  expect(document.querySelector("details")).toBeNull();
});

test("a run that did not reach the pot asks for a look at the emitter, not for more runs", () => {
  render(<WateringNeedPanel need={need({ status: "check_emitter", runs_needed: null })} />);
  expect(facts()[0]).toBe("NeededCheck the emitter");
  expect(needSentence({ status: "check_emitter", runs_needed: null, runs_scheduled: 4 })).toMatch(/more runs would not help/);
});

test("a pot that was still wet gets no number, and the words say that fewer runs may do", () => {
  render(<WateringNeedPanel need={need({ status: "still_wet", runs_needed: null })} />);
  expect(facts()[0]).toBe("NeededStill wet");
  expect(screen.getByText(/fewer runs may do/)).toBeTruthy();
});

test("the words follow the two numbers, and a pot outside its range at 06:00 is named", () => {
  expect(needSentence(need({ runs_needed: 4 }))).toBe("The schedule matches what the pots need.");
  expect(needSentence(need({ runs_needed: 5 }))).toBe("The schedule waters less often than the pots need.");
  const at = (morning_pct: number | null) => morningNotes(need({ probes: [{ probe: SOUTH, status: "needs", runs_needed: 2, morning_pct }] }));
  expect([at(40), at(60), at(null)]).toEqual([[], [], []]);
  expect(at(39)).toEqual(["South Wall read 39.0% at 06:00, below the range of 40 to 60%."]);
  expect(at(61.5)[0]).toContain("above the range");
});
