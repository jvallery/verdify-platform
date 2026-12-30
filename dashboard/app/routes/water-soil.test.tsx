// @vitest-environment jsdom
// SPDX-License-Identifier: MIT
// Water → Soil (screens section 3.4, SO-01 to SO-04), History's daily-record water (W-31) and Today's Misting block
// (W-30) in the app shell against the fixture API in process, at 10:42 America/Denver on Monday 2026-11-02.
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createRoutesStub } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import { FakeResizeObserver, MockPlot } from "../charts/fixtures/uplot-mock";
import { AppShell } from "../components/app-shell";
import { text } from "../components/test-render";
import { fixture } from "../../e2e/fixtures/index.mjs";
import { SoilTargetForm } from "../components/water/soil-targets";
import type { SoilTargets } from "../lib/operator-api";
import { NOW, advance, renderWithApi, startFixtureApi, stopFixtureApi, writes, type FixtureOptions } from "../lib/test-fixture-api";
import Water from "./water";
import WaterBoard from "./water-board";
import WaterHistory from "./water-history";
import WaterSoil from "./water-soil";

vi.mock("uplot", async () => ({ default: (await import("../charts/fixtures/uplot-mock")).MockPlot }));

const BUILD = "fedcba9876543210fedcba9876543210fedcba98";
afterEach(() => { cleanup(); stopFixtureApi(); vi.unstubAllGlobals(); MockPlot.reset(); });

function open(path: string, options: FixtureOptions = {}) {
  const api = startFixtureApi(options);
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
  const Stub = createRoutesStub([{
    path: "/", Component: () => <AppShell build={BUILD} authError={null} />,
    children: [{ path: "water", Component: Water, children: [
      { index: true, Component: WaterBoard }, { path: "history", Component: WaterHistory }, { path: "soil", Component: WaterSoil },
    ] }],
  }]);
  render(<Stub initialEntries={[path]} />);
  return api;
}
const load = async () => { await advance(0); await act(async () => { await vi.dynamicImportSettled(); }); await advance(5); await advance(5); };
const panel = (name: string) => screen.getByRole("region", { name });

test("Soil: one panel per probe zone; a probe the registry does not serve says it has not reported and draws nothing, never zero", async () => {
  open("/water/soil", { fixture: ["in-band", "soil-west-unserved"] });
  await load();
  const south1 = panel("South Wall");
  expect(text(south1.querySelector('[data-measure="moisture"] .wat-soil-value'))).toMatch(/^\d+\.\d%$/);
  expect(text(south1)).toMatch(/The probe last answered|Silent: the probe last answered/);
  const west = panel("West Wall");
  expect(west.querySelector(".wat-soil-stat")).toBeNull();
  expect(text(west)).toContain("This probe has not reported in the last 7 days.");
  expect(text(west)).toContain("No reading");
  expect(text(west)).not.toMatch(/\b0\.0%/);
  // The range for every zone, from the soil target rows.
  expect(text(west.querySelector(".wat-soil-range-kv"))).toBe("Range35.0% to 55.0%Wilt18.0%Saturation75.0%");
  expect(document.body.textContent).not.toMatch(/\btarget\b/i);
});

test("Soil: the answer first, conductivity in whole µS/cm, and a silent probe's readings a dash, never its last number as current", async () => {
  open("/water/soil");
  await load();
  // The answer first (design review A4); one key for the zones' charts (A3).
  expect(text(document.querySelector("[data-answer]"))).toMatch(/moisture range\.$/);
  expect(document.querySelectorAll(".wat-soil-group > .chart-key")).toHaveLength(1);
  expect(text(panel("South Wall").querySelector('[data-measure="ec"] .wat-soil-value'))).toMatch(/^[\d,]+ µS\/cm$/);
  cleanup(); stopFixtureApi();
  // B10: south 1 silent for three days.
  open("/water/soil", { fixture: ["in-band", "soil-silent"] });
  await load();
  const south1 = panel("South Wall");
  expect([...south1.querySelectorAll(".wat-soil-value")].map((node) => text(node))).toEqual(["—", "—", "—"]);
  expect(text(document.querySelector("[data-answer]"))).toContain("South Wall has not answered for over 2 hours.");
});

test("Soil: a moisture that stood still all week and a marked pH are not trusted: no value, no line, not in the answer (#2197)", async () => {
  open("/water/soil", { fixture: ["in-band", "soil-not-trusted"] });
  await load();
  const west = panel("West Wall");
  expect(text(west)).toContain("Not trusted");
  expect(text(west)).toContain("Stuck at 100.0% for 7 days: not trusted. The probe last answered");
  expect(text(west)).toContain("The moisture reading is not trusted, so nothing is drawn.");
  expect(text(west.querySelector('[data-measure="moisture"] dd'))).toBe("—not trusted");
  // Its other measures are read as before.
  expect(text(west.querySelector('[data-measure="ph"] .wat-soil-value'))).toMatch(/^4\.\d/);
  expect(text(panel("South Wall").querySelector('[data-measure="ph"] dd'))).toBe("—not trusted");
  expect(text(document.querySelector("[data-answer]"))).not.toContain("West Wall");
  expect(text(document.querySelector(".wat-summary"))).toContain("1 not trusted");
  // The trends leave a marked reading out.
  const ph = text(within(panel("Probe trends")).getByRole("region", { name: "pH" }));
  expect(ph).toContain("West Wall");
  expect(ph).not.toContain("South Wall");
});

test("Soil: an operator edits a zone's range in place and sends only what changed; a viewer sees no Edit", async () => {
  const api = open("/water/soil", { fixture: "in-band" });
  await load();
  fireEvent.click(screen.getByRole("button", { name: "Edit West Wall moisture range" }));
  const form = within(screen.getByRole("form", { name: "Edit West Wall moisture range" }));
  fireEvent.change(form.getByLabelText("Low end of the range"), { target: { value: "38" } });
  fireEvent.click(form.getByRole("button", { name: "Save" }));
  await advance(0);
  expect(writes(api).map((row) => [row.operationId, row.body])).toEqual([["API-SOIL-02", { min_pct: 38 }]]);
  cleanup(); stopFixtureApi();
  open("/water/soil", { fixture: ["in-band", "viewer-session"] });
  await load();
  expect(screen.queryByRole("button", { name: /moisture range/ })).toBeNull();
  expect(document.querySelectorAll("[data-write-control]")).toHaveLength(0);
});

test("Soil: the range form leaves alone what somebody else changed while it was open", async () => {
  const api = startFixtureApi({ fixture: "in-band" });
  const west = (fixture("in-band", { now: NOW })["API-SOIL-01"] as SoilTargets).targets.find((target) => target.zone === "west")!;
  const done = vi.fn();
  const { rerender } = renderWithApi(<SoilTargetForm target={west} onDone={done} />);
  // The page has read the zone again behind the open form, with the other person's values.
  rerender(<SoilTargetForm target={{ ...west, wilt_pct: west.wilt_pct + 1, notes: "Repotted" }} onDone={done} />);
  fireEvent.change(screen.getByLabelText("Low end of the range"), { target: { value: "38" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await advance(0);
  expect(writes(api).map((row) => [row.operationId, row.body])).toEqual([["API-SOIL-02", { min_pct: 38 }]]);
  expect(done).toHaveBeenCalledTimes(1);
});

test("Soil: when the soil target rows fail the page says so with Retry, and Stop all water stays", async () => {
  open("/water/soil", { fixture: "in-band", fail: { "API-SOIL-01": 503 } });
  await load();
  await advance(30_000);
  expect(screen.getAllByRole("button", { name: /Retry/ }).length).toBeGreaterThan(0);
  expect(screen.getAllByRole("button", { name: /Stop all water|Stop all/ }).length).toBeGreaterThan(0);
});

test("Soil: unreadable thresholds give a field error and do not close or write", async () => {
  const api = open("/water/soil");
  await load();
  fireEvent.click(screen.getByRole("button", { name: "Edit West Wall moisture range" }));
  const form = within(screen.getByRole("form", { name: "Edit West Wall moisture range" }));
  const field = form.getByLabelText("Low end of the range");
  fireEvent.change(field, { target: { value: "abc" } });
  fireEvent.click(form.getByRole("button", { name: "Save" }));
  await advance(0);
  expect(field.getAttribute("aria-invalid")).toBe("true");
  expect(form.getByText("Enter a number")).toBeTruthy();
  expect(writes(api)).toEqual([]);
});

test.each(["API-30", "API-13"])("Misting marks held data stale when %s fails to refresh", async (id) => {
  const api = open("/water");
  await load();
  expect(panel("Misting").getAttribute("data-state")).toBe("ready");
  api.respond({ method: "POST", url: "/__control", body: JSON.stringify({ fixture: "in-band", fail: { [id]: 503 } }) });
  await advance(15_000);
  expect(panel("Misting").getAttribute("data-state")).toBe("stale");
});

test("History: the day's water from the daily record, named as the source, with watering and mist as two figures (#2194)", async () => {
  open("/water/history?range=90d", { fixture: "in-band" });
  await load();
  const record = panel("The day's water, from the daily record");
  expect(text(record)).toContain("Source: the daily record");
  // The newest complete day, not today.
  expect([...record.querySelectorAll(".wat-record-day > div")].map((item) => text(item)))
    .toEqual(["Sun 1 Nov, watering38 gal", "Mist and fog6 gal", "House2 gal", "Total metered46 gal · meter count incomplete"]);
  // Each figure has its own chart with its own mean.
  expect(["Watering per day", "Mist and fog per day"].map((title) => {
    const chart = within(record).getByRole("group", { name: new RegExp(`^${title}`) });
    fireEvent.keyDown(chart, { key: "End" });
    return text(chart.nextElementSibling);
  })).toEqual(["Nov 2 · so far, 0 gal, 7-day mean 31 gal", "Nov 2 · so far, 1 gal, 7-day mean 5 gal"]);
  const days = within(record).getAllByRole("row", { hidden: true }).map((row) => text(row));
  expect(days).toContain("DayWateringMist and fogHouseTotal metered");
  expect(days).toContain("Mon 2 Nov · so far0 gal1 gal0 gal1 gal");
  // A day with no record is a gap, never 0.
  expect(days.at(-1)).toMatch(/————$/);
});

test("Today: Misting says whether misters and fog are wanted, from the law, and how the controller picks a zone", async () => {
  open("/water", { fixture: "in-band" });
  await load();
  const misting = panel("Misting");
  expect([...misting.querySelectorAll(".wat-mist-row")].map((row) => [row.getAttribute("data-rule"), text(row.querySelector(".wat-mist-head"))])).toEqual([
    ["mist", "Misters Not wanted"], ["fog", "Fog Not wanted"],
  ]);
  expect(text(misting)).toContain("center, south, west, east");
  expect(text(misting)).not.toMatch(/target|bypass|survival|burst|per-zone/i);
});
