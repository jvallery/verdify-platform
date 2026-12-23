// @vitest-environment jsdom
// SPDX-License-Identifier: MIT
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { dailySeries } from "./fixtures/daily";
import bandFixture from "./fixtures/band.json";
import metricsFixture from "./fixtures/metrics.json";
import reasonsFixture from "./fixtures/series-gap-reasons.json";
import holeFixture from "./fixtures/series-hole.json";
import historyFixture from "./fixtures/setting-history.json";
import { FakeResizeObserver, MockPlot, TOKENS, created, load, media, setTokens } from "./fixtures/uplot-mock";
import { TimeSeries, buildTimeSeriesModel, tickDecimals, tickIncrements, traceTokens, valueAxis, type TimeSeriesProps } from "./time-series";
import type { BandTimeline, MetricDef, Series, SettingHistory } from "./types";

vi.mock("uplot", async () => ({ default: (await import("./fixtures/uplot-mock")).MockPlot }));

const NBSP = "\u00a0";
const metrics = load<MetricDef[]>(metricsFixture);
const metric = (key: string) => metrics.find((item) => item.key === key)!;
const epoch = (instant: string) => Date.parse(instant) / 1000;
const NOW = epoch("2026-11-01T10:00:00Z");
const RANGE = { from: epoch("2026-11-01T06:00:00Z"), to: epoch("2026-11-01T22:00:00Z") };
const HOLE = [38, 39, 40, 41, 42, 43];
const settle = () => act(async () => { await vi.dynamicImportSettled(); });

function props(overrides: Partial<TimeSeriesProps> = {}): TimeSeriesProps {
  return { series: load<Series>(holeFixture), metrics: [metric("climate.temp_avg")], now: NOW, xRange: RANGE, ...overrides };
}
async function mount(overrides: Partial<TimeSeriesProps> = {}) {
  const view = render(<TimeSeries {...props(overrides)} />);
  await settle();
  const plot = created[created.length - 1];
  plot.fire("ready");
  return { ...view, plot };
}
async function openTable(container: HTMLElement) {
  const details = container.querySelector<HTMLDetailsElement>("details.chart-table")!;
  act(() => { details.open = true; details.dispatchEvent(new Event("toggle")); });
  await waitFor(() => expect(details.querySelector("table")).toBeTruthy());
  return details;
}
const tooltip = (plot: MockPlot) => [...plot.over.querySelectorAll(".chart-tooltip > div")].map((line) => line.textContent);

const { createObjectURL, revokeObjectURL } = URL;
beforeEach(() => {
  MockPlot.reset(); FakeResizeObserver.instances = [];
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
  vi.stubGlobal("matchMedia", media({ narrow: false, fine: true }));
  // jsdom has no Blob URLs.
  URL.createObjectURL = vi.fn(() => "blob:csv");
  URL.revokeObjectURL = vi.fn();
  setTokens();
});
afterEach(() => {
  cleanup(); vi.unstubAllGlobals(); document.documentElement.removeAttribute("style");
  URL.createObjectURL = createObjectURL; URL.revokeObjectURL = revokeObjectURL;
});

test("a 30-minute hole reaches uPlot as nulls with spanGaps false, the summary reads 1 gap, and nothing reads 0", async () => {
  const { container, plot } = await mount();
  const temp = plot.data[1] as (number | null)[];
  expect(HOLE.map((index) => temp[index])).toEqual([null, null, null, null, null, null]);
  expect(temp.filter((value) => value === 0)).toEqual([]);
  expect(plot.opts.series[1]).toMatchObject({ label: "Indoor temperature", spanGaps: false, width: 2, stroke: TOKENS["--c-temp"] });
  // Nothing is joined or faked: x is the Series' own bucket starts, one uPlot series per metric.
  expect(plot.data[0]).toEqual(load<Series>(holeFixture).t);
  expect(plot.opts.series).toHaveLength(2);
  expect(container.querySelector(".plot-summary")!.textContent).toMatch(/, 1 gap$/);
  // The tooltip inside the hole: a dash, never 0, and the outage in words.
  plot.hover(epoch("2026-11-01T09:20:00Z"), 40);
  expect(tooltip(plot)).toEqual(["11/01/2026 02:20 GMT-07:00", "Indoor temperature —", "No data 02:10–02:40: controller connection lost"]);
  // The data table: the run's first row carries the reason; every hole cell is a dash.
  const details = await openTable(container);
  const rows = [...details.querySelectorAll("tbody tr")];
  expect(details.querySelector("summary")!.textContent).toBe("Data table · 48 rows");
  expect(HOLE.map((index) => rows[index].children[1].textContent)).toEqual(["—", "—", "—", "—", "—", "—"]);
  expect(rows[38].lastElementChild!.textContent).toBe("No data 02:10–02:40: controller connection lost");
  expect(rows[39].lastElementChild!.textContent).toBe("");
  expect([...details.querySelectorAll("tbody td")].some((cell) => /^0(\.0)?(\u00a0°F)?$/.test(cell.textContent || ""))).toBe(false);
});

test("a gaps row's reason reads in words, an unknown one raw, and a run with no row only its start and end", async () => {
  const { plot, container } = await mount({ series: load<Series>(reasonsFixture) });
  plot.hover(epoch("2026-11-01T08:25:00Z"), 29);
  expect(tooltip(plot)).toEqual(["11/01/2026 01:25 GMT-07:00", "Indoor temperature —", "No data 01:20 GMT-07:00–01:30 GMT-07:00"]);
  plot.hover(epoch("2026-11-01T09:10:00Z"), 38);
  expect(tooltip(plot).slice(1)).toEqual(["Indoor temperature —", "No data 02:10–02:40: ingestor restarted"]);
  // The trailing bucket is still filling: a dash, and no gap line.
  plot.hover(epoch("2026-11-01T09:55:00Z"), 47);
  expect(tooltip(plot).slice(1)).toEqual(["Indoor temperature —"]);
  expect(container.querySelector(".plot-summary")!.textContent).toMatch(/, 2 gaps$/);
  cleanup();
  const unknown = load<Series>(reasonsFixture);
  unknown.gaps![0].reason = "watchdog_reset";
  const next = await mount({ series: unknown });
  next.plot.hover(epoch("2026-11-01T09:10:00Z"), 38);
  expect(tooltip(next.plot)[2]).toBe("No data 02:10–02:40: watchdog_reset");
});

test("on 2026-11-01 axis times from 01:00 to 01:59 carry their short zone, and tooltip and data-table times their offset, at 1440 and 390 px", async () => {
  const { plot, container } = await mount();
  const values = plot.opts.axes![0].values as (self: unknown, splits: number[], axis: number, space: number, increment: number) => string[];
  const passes = [epoch("2026-11-01T07:00:00Z"), epoch("2026-11-01T07:59:00Z"), epoch("2026-11-01T08:00:00Z"), epoch("2026-11-01T08:59:00Z")];
  expect(values(plot, passes, 0, 110, 3600)).toEqual(["Nov 1 01:00 MDT", "01:59 MDT", "01:00 MST", "01:59 MST"]);
  vi.stubGlobal("matchMedia", media({ narrow: true }));
  expect(values(plot, passes, 0, 64, 3600)).toEqual(["01:00 MDT", "01:59 MDT", "01:00 MST", "01:59 MST"]);
  expect(values(plot, [epoch("2026-11-01T06:00:00Z"), epoch("2026-11-01T09:00:00Z")], 0, 64, 3600)).toEqual(["Nov 1", "02:00"]);
  plot.hover(epoch("2026-11-01T07:30:00Z"), 18);
  expect(tooltip(plot)[0]).toBe("11/01/2026 01:30 GMT-06:00");
  plot.hover(epoch("2026-11-01T08:30:00Z"), 30);
  expect(tooltip(plot)[0]).toBe("11/01/2026 01:30 GMT-07:00");
  const details = await openTable(container);
  const times = [...details.querySelectorAll("tbody tr th")].map((cell) => cell.textContent);
  expect(times.slice(12, 24).every((time) => /^11\/01\/2026 01:[0-5]\d GMT-06:00$/.test(time!))).toBe(true);
  expect(times.slice(24, 36).every((time) => /^11\/01\/2026 01:[0-5]\d GMT-07:00$/.test(time!))).toBe(true);
  expect(details.querySelector("tbody time")!.getAttribute("datetime")).toBe("2026-11-01T06:00:00.000Z");
});

test("steps: a request dashed amber and never the device line, no plan marker; no words in the plot but Now", async () => {
  const history = load<SettingHistory>(historyFixture);
  const { plot } = await mount({ metrics: [metric("climate.vpd_avg")], band: load<BandTimeline>(bandFixture), settings: [{ history }] });
  plot.draw();
  const ctx = plot.ctx;
  // Every hook restores the context it changed: uPlot caches its styles between draws.
  expect(ctx.depth).toBe(0);
  const kpa = (value: string) => `${value}${NBSP}kPa`;
  // The only words in the plot (#1354): the steps, the bounds and the band are named in the key, tooltip and notes.
  expect(ctx.texts.map((item) => [item.text, item.color])).toEqual([["Now", TOKENS["--text"]]]);
  const strokes = (color: string, dash: number[]) => ctx.strokes.filter((stroke) => stroke.stroke === color && JSON.stringify(stroke.dash) === JSON.stringify(dash));
  // The plan markers are retired (screens.md 7.1): API-12's waypoints draw nothing.
  expect(strokes(TOKENS["--text-3"], [8, 4])).toHaveLength(0);
  expect(strokes(TOKENS["--c-vpd"], [8, 4])).toHaveLength(0);
  // Requested: amber, dashed [6,4], its own stroke; the device line is solid forest.
  const requested = strokes(TOKENS["--c-requested"], [6, 4]);
  expect(requested).toHaveLength(1);
  expect(requested[0].width).toBe(2);
  const device = strokes(TOKENS["--accent"], []);
  expect(device).toHaveLength(2);
  expect(device.every((stroke) => stroke.path.every(([, y]) => y !== requested[0].path[1][1]))).toBe(true);
  // The now line: a 1 px --text rule (design system v2 §5).
  expect(ctx.strokes.some((stroke) => stroke.stroke === TOKENS["--text"] && stroke.width === 1)).toBe(true);
  // The setting's min 0.50 and max 2.50 are its allowed range, not climate: no dotted bound on a climate panel (#1354).
  expect(strokes(TOKENS["--text-3"], [1, 3])).toHaveLength(0);
  // The band wash under the grid, its 1px edges above it.
  expect(ctx.fills.some((fill) => fill.color === TOKENS["--c-band-wash"])).toBe(true);
  expect(ctx.strokes.some((stroke) => stroke.stroke === TOKENS["--c-band-edge"] && stroke.width === 1)).toBe(true);
  // The tooltip names the request's state and the band; nothing ahead of now but the band.
  plot.hover(epoch("2026-11-01T09:50:00Z"), 46);
  expect(tooltip(plot).slice(2)).toEqual([`Band in force ${kpa(String(load<BandTimeline>(bandFixture).band.vpd_low[15]!.toFixed(2)))}–${kpa(load<BandTimeline>(bandFixture).band.vpd_high[15]!.toFixed(2))}`, `mister_engage_kpa device ${kpa("1.50")}`, `mister_engage_kpa REQUESTED ${kpa("1.55")} · jason`]);
  plot.hover(epoch("2026-11-01T19:00:00Z"), 47);
  expect(tooltip(plot).some((line) => /SUPERSEDED|PLANNED|plan/.test(line))).toBe(false);
});

test("the RH panel's request keeps the amber dash, unlabelled in the plot", async () => {
  const history = load<SettingHistory>(historyFixture);
  const percent = (value: number | null) => (value === null ? null : value * 50);
  const rh: SettingHistory = {
    ...history, param: "fog_rh_ceiling_pct", unit: "%", min: 50, max: 95,
    desired: history.desired.map((row) => ({ ...row, param: "fog_rh_ceiling_pct", value: percent(row.value) })),
    readback: history.readback.map((point) => ({ ...point, value: percent(point.value) })),
  };
  const { plot } = await mount({ metrics: [metric("climate.rh_avg")], settings: [{ history: rh }] });
  plot.draw();
  const label = (text: string) => plot.ctx.texts.find((item) => item.text === text);
  expect(plot.ctx.strokes.some((stroke) => stroke.stroke === TOKENS["--c-rh"] && JSON.stringify(stroke.dash) === "[8,4]")).toBe(false);
  expect(label("77.5% REQUESTED")).toBeUndefined();
  expect(plot.ctx.strokes.some((stroke) => stroke.stroke === TOKENS["--c-requested"] && JSON.stringify(stroke.dash) === "[6,4]")).toBe(true);
});

test("a climate panel draws no bound even inside its y range; the setting's own history does, unlabelled", async () => {
  const history = load<SettingHistory>(historyFixture);
  history.max = 1.75;
  const { plot } = await mount({ metrics: [metric("climate.vpd_avg")], settings: [{ history }] });
  plot.draw();
  expect(plot.ctx.strokes.filter((stroke) => stroke.stroke === TOKENS["--text-3"] && JSON.stringify(stroke.dash) === "[1,3]")).toHaveLength(0);
  expect(plot.ctx.texts.some((item) => item.text.includes("1.75"))).toBe(false);
  expect(buildTimeSeriesModel(props({ metrics: [metric("climate.vpd_avg")], settings: [{ history }] })).bounds).toEqual([]);
  expect(buildTimeSeriesModel(props({ series: null, metrics: [], unit: "kPa", settings: [{ history }] })).bounds.map((bound) => bound.kind)).toEqual(["min", "max"]);
});

test("the y range is the band plus half its width each side, widened to the shown traces; a setting step never stretches it (#1354)", async () => {
  const history = load<SettingHistory>(historyFixture);
  const band = load<BandTimeline>(bandFixture);
  const { plot } = await mount({ metrics: [metric("climate.vpd_avg")], band, settings: [{ history }] });
  plot.draw();
  const model = buildTimeSeriesModel({ ...props({ metrics: [metric("climate.vpd_avg")], band, settings: [{ history }] }) });
  const width = Math.max(...model.runs.flatMap((run) => run.high.map((value, index) => value - run.low[index])));
  const low = Math.min(...model.runs.flatMap((run) => run.low)) - width / 2, high = Math.max(...model.runs.flatMap((run) => run.high)) + width / 2;
  // Under and over the band, half its width of room, which no trace reaches: the band keeps both edges in view.
  expect(plot.scales.y.min).toBeCloseTo(low, 9);
  // The device step at 1.80 kPa is past the band's half width, yet the range stays on the band: the key says it is above.
  expect(plot.scales.y.max).toBeCloseTo(high, 9);
  expect(high).toBeLessThan(1.8);
});

test("400 daily summaries draw one point per day and say so; heap reads kB and is beyond retention before its retained_from", async () => {
  const series = dailySeries();
  const range = { from: epoch(series.from), to: epoch(series.to) };
  const temp = await mount({ series, metrics: [metric("climate.temp_avg")], now: range.to, xRange: range });
  expect(temp.plot.opts.series[1].points).toMatchObject({ show: true });
  const notes = [...temp.container.querySelectorAll(".chart-notes li")].map((note) => note.textContent);
  expect(notes).toEqual(["one point per day · daily summaries"]);
  cleanup();
  const heap = await mount({ series, metrics: [metric("diagnostics.heap_free_kb")], now: range.to, xRange: range });
  expect([...heap.container.querySelectorAll(".chart-notes li")].map((note) => note.textContent)).toEqual(["beyond retention (180 days kept)"]);
  heap.plot.draw();
  expect(heap.plot.ctx.texts.some((item) => item.text === "beyond retention (180 days kept)")).toBe(true);
  expect(heap.plot.ctx.rects.some((rect) => rect.color === TOKENS["--surface-2"] && rect.width > 0)).toBe(true);
  // The data table says so too, on its first row.
  const table = await openTable(heap.container);
  expect(table.querySelector("tbody tr")!.lastElementChild!.textContent).toBe("beyond retention (180 days kept)");
  // No line before retained_from: nulls, which count against coverage but are no gap.
  expect((heap.plot.data[1] as (number | null)[]).slice(0, 200).every((value) => value === null)).toBe(true);
  expect(heap.container.querySelector(".plot-summary")!.textContent).toMatch(/coverage 4\d\.\d%, 0 gaps$/);
  const ticks = heap.plot.opts.axes![1].values as (self: unknown, splits: number[]) => string[];
  // Ticks are numbers only, at their step's decimals: the unit sits in the chart's head (redesign §7.1).
  expect(ticks(heap.plot, [30, 36])).toEqual(["30", "36"]);
  expect(heap.plot.opts.axes![1].incrs).toEqual(tickIncrements(0));
  heap.plot.hover(range.from + 10 * 86_400, 10);
  expect(tooltip(heap.plot).slice(1)).toEqual(["Free heap —", "beyond retention (180 days kept)"]);
});

/** The PAR meter's daily light sum, November 27 to December 1: two days in a row without a sum, and today still running. */
function lightSum(): Partial<TimeSeriesProps> {
  const at = (day: string) => epoch(`${day}T07:00:00Z`);
  const t = ["2026-11-27", "2026-11-28", "2026-11-29", "2026-11-30", "2026-12-01"].map(at);
  const avg = [3.14, null, null, 3.09, null];
  const reason = [null, "source_coverage_low", "source_reading_missing", null, "source_day_incomplete"];
  const sum = { ...metric("climate.temp_avg"), key: "daily.dli_mol_m2_day", label: "Daily light sum (DLI)", group: "light", unit: "mol/m²/d", cadence_s: 86_400 };
  const series: Series = {
    ...load<Series>(holeFixture), from: "2026-11-27T07:00:00Z", to: "2026-12-02T07:00:00Z", bucket_s: 86_400, t, gaps: [], server_time: "2026-12-01T18:00:00Z",
    series: { [sum.key]: { avg, min: avg, max: avg, count: avg.map((value) => (value === null ? 0 : 1)), source: "scorecard", retained_from: null, reason } },
  };
  return { series, metrics: [sum], now: at("2026-12-01") + 11 * 3600, xRange: { from: t[0], to: at("2026-12-02") } };
}

test("today's light sum says that the day is not over yet, in the tooltip and in the table, never the API's code", async () => {
  const { plot, container } = await mount(lightSum());
  plot.hover(epoch("2026-12-01T07:00:00Z"), 4);
  expect(tooltip(plot)).toEqual(["12/01/2026 00:00 GMT-07:00", "Daily light sum (DLI) —", "the day is not over yet"]);
  const details = await openTable(container);
  expect([...details.querySelectorAll("tbody tr")][4].lastElementChild!.textContent).toBe("the day is not over yet");
  expect(container.textContent).not.toMatch(/source_/);
});

test("two missing days in a row each say their own reason, instead of one \"No data\" for both", async () => {
  const { plot, container } = await mount(lightSum());
  plot.hover(epoch("2026-11-28T07:00:00Z"), 1);
  expect(tooltip(plot)[2]).toBe("the PAR meter reported for less than 98% of the day");
  plot.hover(epoch("2026-11-29T07:00:00Z"), 2);
  expect(tooltip(plot)[2]).toBe("no reading from the PAR meter");
  const details = await openTable(container);
  expect([...details.querySelectorAll("tbody tr")].slice(0, 4).map((row) => row.lastElementChild!.textContent)).toEqual([
    "", "the PAR meter reported for less than 98% of the day", "no reading from the PAR meter", "",
  ]);
  // The two days are still one gap.
  expect(container.querySelector(".plot-summary")!.textContent).toMatch(/, 1 gap$/);
});

test("a stale series stops at its last sample and says so; nothing is extended to now", async () => {
  const series = load<Series>(holeFixture);
  const avg = series.series["climate.temp_avg"].avg;
  for (let index = 30; index < avg.length; index++) avg[index] = null;
  const { plot, container } = await mount({ series });
  expect(container.querySelector(".chart-note-stale")!.textContent).toBe("STALE · last data 01:25 GMT-07:00");
  expect((plot.data[1] as (number | null)[]).slice(30).every((value) => value === null)).toBe(true);
  expect(container.querySelector(".plot-summary")!.textContent).toMatch(/, 0 gaps$/);
});

test("legend: none for one series; with two, buttons toggle setSeries and the table and CSV follow what is plotted", async () => {
  const single = await mount();
  expect(single.container.querySelector(".chart-legend")).toBeNull();
  cleanup();
  const series = load<Series>(holeFixture);
  series.series["climate.outdoor_temp_f"] = { ...series.series["climate.temp_avg"], avg: series.series["climate.temp_avg"].avg.map((value) => (value === null ? null : value - 20)) };
  const urls: Blob[] = [];
  URL.createObjectURL = vi.fn((blob: Blob) => { urls.push(blob); return `blob:csv-${urls.length}`; });
  URL.revokeObjectURL = vi.fn();
  const { plot, container } = await mount({ series, metrics: [metric("climate.temp_avg"), metric("climate.outdoor_temp_f")] });
  expect(plot.opts.series.map((item) => item.stroke)).toEqual([undefined, TOKENS["--c-temp"], TOKENS["--c-outdoor"]]);
  const legend = within(container.querySelector<HTMLElement>(".chart-legend")!);
  const outdoor = legend.getByRole("button", { name: "Outdoor temperature" });
  expect(outdoor.getAttribute("aria-pressed")).toBe("true");
  expect(outdoor.querySelector(".chart-swatch")!.getAttribute("data-token")).toBe("c-outdoor");
  const link = screen.getByRole("link", { name: "CSV of this window" });
  expect(link.getAttribute("download")).toMatch(/^verdify-indoor-temperature-outdoor-temperature-f-2026-11-01T0000-2026-11-01T1500\.csv$/);
  // A byte-order mark leads the file (Blob.text() drops it when decoding).
  expect([...new Uint8Array(await urls[0].arrayBuffer()).slice(0, 3)]).toEqual([0xef, 0xbb, 0xbf]);
  expect((await urls[0].text()).split("\r\n")[0]).toBe("time (America/Denver),climate.temp_avg (°F),climate.outdoor_temp_f (°F)");
  fireEvent.click(outdoor);
  expect(outdoor.getAttribute("aria-pressed")).toBe("false");
  expect(plot.seriesCalls).toEqual([{ index: 2, show: false }]);
  await waitFor(() => expect(urls).toHaveLength(2));
  expect((await urls[1].text()).split("\r\n")[0]).toBe("time (America/Denver),climate.temp_avg (°F)");
  const details = await openTable(container);
  expect([...details.querySelectorAll("thead th")].map((cell) => cell.textContent)).toEqual(["Time", "Indoor temperature (°F)", "Note"]);
  vi.stubGlobal("matchMedia", media({ narrow: true }));
  cleanup();
  const narrow = await mount({ series, metrics: [metric("climate.temp_avg"), metric("climate.outdoor_temp_f")] });
  expect(narrow.container.querySelector("details.chart-legend > summary")!.textContent).toBe("Legend");
});

test("the plot is an image that names what is plotted and says a table follows; markup has no style attribute", async () => {
  const { container } = await mount({ metrics: [metric("climate.vpd_avg")], band: load<BandTimeline>(bandFixture), settings: [{ history: load<SettingHistory>(historyFixture), label: "VPD Mister Engage" }] });
  const image = container.querySelector("[role=img]")!;
  expect(image.getAttribute("aria-label")).toBe("Indoor VPD in kPa over time, America/Denver, with the band ribbon (Band in force; Stored band), with setting steps for VPD Mister Engage. Gaps are left empty, never zero. The data table follows.");
  expect(container.querySelector("figcaption")!.textContent).toBe("Indoor VPD · kPa");
  expect(container.querySelectorAll("[style]")).toHaveLength(0);
});

test("one unit per plot: a metric in another unit is left out; colours never repeat within a panel", () => {
  const model = buildTimeSeriesModel(props({ metrics: [metric("climate.temp_avg"), metric("climate.rh_avg")] }));
  expect(model.traces.map((trace) => trace.key)).toEqual(["climate.temp_avg"]);
  expect(traceTokens([metric("climate.rh_avg"), metric("climate.soil_moisture_south_1")], "%")).toEqual(["--c-rh", "--eq-fan2"]);
  expect(traceTokens([metric("climate.soil_moisture_south_1"), metric("climate.rh_avg")], "%")).toEqual(["--eq-fan2", "--c-rh"]);
  expect(traceTokens([metric("climate.flow_gpm")], "gal/min")).toEqual(["--eq-fan2"]);
  // A second line in a unit takes the next free series token, never the device step's --accent.
  const second = { ...metric("climate.vpd_avg"), key: "climate.vpd_south" };
  expect(traceTokens([metric("climate.vpd_avg"), second], "kPa")).toEqual(["--c-vpd", "--eq-fan2"]);
  expect(tickIncrements(2).slice(0, 6)).toEqual([0.01, 0.02, 0.05, 0.1, 0.2, 0.25]);
});

test("y ticks are numbers only, at the decimals their step needs and never more than the unit prints", () => {
  expect([tickDecimals(5, "°F"), tickDecimals(2.5, "°F"), tickDecimals(0.25, "kPa"), tickDecimals(0.1, "kPa"), tickDecimals(20, "%")]).toEqual([0, 1, 2, 1, 0]);
  expect([tickDecimals(undefined, "kPa"), tickDecimals(0.001, "kPa"), tickDecimals(0.5, "min")]).toEqual([2, 2, 0]);
  const values = valueAxis("°F", TOKENS).values as (self: unknown, splits: number[], axis: number, space: number, increment: number) => string[];
  expect(values(null, [60, 65, 70], 1, 30, 5)).toEqual(["60", "65", "70"]);
  expect(values(null, [62.5, 65], 1, 30, 2.5)).toEqual(["62.5", "65.0"]);
  const kpa = valueAxis("kPa", TOKENS).values as typeof values;
  expect(kpa(null, [0.5, 1, 1.5], 1, 30, 0.5)).toEqual(["0.5", "1.0", "1.5"]);
  expect(kpa(null, [-0.25, 0, 0.25], 1, 30, 0.25)).toEqual(["−0.25", "0.00", "0.25"]);
});

test("a parent re-render with fresh arrays of the same data repaints nothing; a newer Series updates the chart in place", async () => {
  const series = load<Series>(holeFixture);
  const history = load<SettingHistory>(historyFixture);
  const base = { series, metrics: [metric("climate.vpd_avg")], settings: [{ history }] };
  const { plot, rerender } = await mount(base);
  const blobs = vi.mocked(URL.createObjectURL).mock.calls.length;
  rerender(<TimeSeries {...props({ ...base, metrics: [metric("climate.vpd_avg")], settings: [{ history }] })} />);
  expect(plot.dataUpdates).toHaveLength(0);
  expect(vi.mocked(URL.createObjectURL).mock.calls.length).toBe(blobs);
  // The next poll: the same chart takes the new data, and no second uPlot is built.
  const newer = load<Series>(holeFixture);
  newer.series["climate.vpd_avg"].avg[47] = 0.97;
  rerender(<TimeSeries {...props({ ...base, series: newer })} />);
  expect(plot.dataUpdates).toHaveLength(1);
  expect((plot.dataUpdates[0][1] as (number | null)[])[47]).toBe(0.97);
  expect(created).toHaveLength(1);
});

test("a settings-only chart: the plot holds only steps; the legend, the data table and the CSV all follow them", async () => {
  const history = load<SettingHistory>(historyFixture);
  const urls: Blob[] = [];
  URL.createObjectURL = vi.fn((blob: Blob) => { urls.push(blob); return `blob:csv-${urls.length}`; });
  const { plot, container } = await mount({ series: null, metrics: [], unit: "kPa", settings: [{ history, label: "VPD Mister Engage", allRequests: true }] });
  expect(plot.data).toEqual([[]]);
  expect(plot.opts.series).toHaveLength(1);
  plot.draw();
  const label = (text: string) => plot.ctx.texts.find((item) => item.text === text);
  // A setting's own history labels its steps (they are its data); a climate chart does not (#1354).
  expect(label("jason · dashboard")).toMatchObject({ color: TOKENS["--warn-text"] });
  // The key names what is drawn: no toggles, as a step is no series.
  expect(container.querySelector(".chart-legend")).toBeNull();
  const key = [...container.querySelectorAll(".chart-key li")];
  // No plan in the key: API-12's waypoints are not drawn (screens.md 7.1).
  expect(key.map((item) => item.textContent)).toEqual(["Device readback", "jason · dashboard", "Min and max"]);
  expect(key.map((item) => [item.querySelector(".chart-key-swatch")!.getAttribute("data-token"), item.querySelector(".chart-key-swatch")!.getAttribute("data-kind")])).toEqual([
    ["accent", "line"], ["c-requested", "dashed"], ["text-3", "dotted"],
  ]);
  // The tooltip at a time with no bucket still names the steps there.
  plot.hover(epoch("2026-11-01T09:50:00Z"), null);
  expect(tooltip(plot)).toEqual(["11/01/2026 02:50 GMT-07:00", `VPD Mister Engage device 1.50${NBSP}kPa`, `VPD Mister Engage requested 1.55${NBSP}kPa · jason · dashboard · REQUESTED · “drier nights”`]);
  // No empty table of buckets: only the steps.
  const details = await openTable(container);
  expect([...details.querySelectorAll("table")].map((table) => table.querySelector("caption")!.textContent)).toEqual([`Setting steps · bounds min 0.50${NBSP}kPa, max 2.50${NBSP}kPa`]);
  expect(details.querySelector("summary")!.textContent).toBe("Data table · 4 rows");
  // One row at each step's start and end inside the window, a column per kind drawn, and who asked beside each request.
  const rows = (await urls[0].text()).split("\r\n");
  expect(rows[0]).toBe("time (America/Denver),mister_engage_kpa device (kPa),mister_engage_kpa requested (kPa),mister_engage_kpa requested by");
  expect(rows.slice(1, -1)).toEqual([
    // The device's 05:58 Z step was in force when the window opened at 06:00 Z; every step ends at now (03:00 local).
    "2026-11-01T00:00:00-06:00,1.6,,",
    "2026-11-01T01:25:00-07:00,1.6,1.5,jason · dashboard",
    "2026-11-01T01:31:00-07:00,1.5,1.5,jason · dashboard",
    "2026-11-01T02:45:00-07:00,1.5,1.55,jason · dashboard",
    "2026-11-01T03:00:00-07:00,,,",
  ]);
  expect(screen.getByRole("link", { name: "CSV of this window" }).getAttribute("download")).toMatch(/^verdify-vpd-mister-engage-kpa-/);
});

test("a settings-only chart with no step shows the message and no key", async () => {
  const history = { ...load<SettingHistory>(historyFixture), desired: [], readback: [] };
  const { container } = render(<TimeSeries series={null} metrics={[]} unit="kPa" settings={[{ history }]} now={NOW} xRange={RANGE} />);
  await settle();
  expect(container.querySelector(".chart-message")!.textContent).toBe("No data in this window");
  expect(container.querySelector(".chart-key")).toBeNull();
  expect(screen.queryByRole("link", { name: "CSV of this window" })).toBeNull();
});

// ---------------------------------------------------------------- the forecast and the cross-check (#1138)
const forecastDef = (key: string, unit: string, label: string): MetricDef => ({ ...metric("climate.temp_avg"), key, unit, label, group: "outdoor", cadence_s: 3600, retention_days: 400, provenance: "DERIVED" });
const FORECAST_TEMP = forecastDef("forecast.temp_f", "°F", "Forecast temperature");
/** A forecast read past NOW (03:00 MST): an hour apiece from 04:00, the issue at 03:00. */
function forecastInput(avg: (number | null)[] = [50, 52, 54]) {
  const t = avg.map((_, index) => NOW + (index + 1) * 3600);
  const series: Series = {
    from: "", to: "", bucket_s: 3600, t, watermark: null, server_time: "", gaps: [],
    series: { [FORECAST_TEMP.key]: { avg, min: avg, max: avg, count: avg.map((value) => (value === null ? 0 : 1)), source: "forecast", retained_from: null, issued_at: "2026-11-01T10:00:00Z" } },
  };
  return { metrics: [FORECAST_TEMP], series };
}
/** The forecast's strokes: dotted [2,3] (design system v2 §5). */
const dashedStrokes = (plot: MockPlot) => plot.ctx.strokes.filter((stroke) => stroke.dash.join() === "2,3");

test("the forecast: dotted 1.5 px in the outdoor token, its issue said once in the notes (never in the plot), in the y range and the tooltip; a data table and CSV rows of its own", async () => {
  const urls: Blob[] = [];
  URL.createObjectURL = vi.fn((blob: Blob) => { urls.push(blob); return `blob:csv-${urls.length}`; });
  const { plot, container } = await mount({ forecast: forecastInput() });
  plot.draw();
  // Joined hour to hour, from its own time arrays: the data columns never hold it.
  const [line] = dashedStrokes(plot);
  expect(line.stroke).toBe(TOKENS["--c-outdoor"]);
  expect(line.width).toBe(1.5);
  expect(line.path).toHaveLength(3);
  expect(plot.data).toHaveLength(2);
  expect(plot.ctx.texts.map((item) => item.text)).not.toContain("Forecast · issued 03:00");
  expect([...container.querySelectorAll(".chart-notes li")].map((node) => node.textContent)).toEqual(["Forecast · issued 03:00"]);
  // The y range reaches it even though no trace does.
  expect(plot.scales.y.max).toBeGreaterThan(54);
  // Left of now the tooltip has no forecast; right of now, the hour in force.
  plot.hover(NOW + 3600 + 600, null);
  expect(tooltip(plot)).toContain(`Forecast temperature 04:00 50.0${NBSP}°F`);
  plot.hover(NOW - 600, 0);
  expect(tooltip(plot).some((row) => row?.startsWith("Forecast temperature"))).toBe(false);
  const details = await openTable(container);
  const table = [...details.querySelectorAll("table")].find((item) => item.caption?.textContent?.includes("Forecast · issued 03:00"))!;
  expect(table.querySelectorAll("tbody tr")).toHaveLength(3);
  const csv = (await urls[urls.length - 1].text()).trimEnd().split("\r\n");
  expect(csv[0]).toBe("time (America/Denver),climate.temp_avg (°F),forecast.temp_f (°F)");
  expect(csv.at(-1)).toBe("2026-11-01T06:00:00-07:00,,54");
});

test("the legend hides the forecast: its line, label, note and CSV column go, and the chart repaints with no rebuild", async () => {
  const urls: Blob[] = [];
  URL.createObjectURL = vi.fn((blob: Blob) => { urls.push(blob); return `blob:csv-${urls.length}`; });
  const { plot, container } = await mount({ forecast: forecastInput() });
  const before = plot.dataUpdates.length;
  fireEvent.click(within(container.querySelector<HTMLElement>(".chart-legend")!).getByRole("button", { name: "Forecast temperature" }));
  await waitFor(() => expect(plot.dataUpdates.length).toBeGreaterThan(before));
  expect(plot.destroyed).toBe(false);
  plot.draw();
  expect(dashedStrokes(plot)).toEqual([]);
  expect(plot.ctx.texts.map((item) => item.text)).not.toContain("Forecast · issued 03:00");
  expect(container.querySelector(".chart-notes")).toBeNull();
  await waitFor(() => expect(urls.length).toBeGreaterThan(1));
  expect((await urls[urls.length - 1].text()).split("\r\n")[0]).toBe("time (America/Denver),climate.temp_avg (°F)");
});

test("a forecast hour missing stays a gap, and a lone hour draws as a dot", async () => {
  const { plot } = await mount({ forecast: forecastInput([50, null, 54]) });
  plot.draw();
  expect(dashedStrokes(plot)).toEqual([]);
  expect(plot.ctx.rects.filter((rect) => rect.color === TOKENS["--c-outdoor"])).toHaveLength(2);
});

test("a reference key (the drying line) draws 1.5 px dashed in the accent and takes no palette colour from the measured line", async () => {
  const south = { ...metric("climate.vpd_avg"), key: "climate.vpd_south", label: "South VPD" };
  const line = { ...metric("climate.vpd_avg"), key: "derived.drying_line_kpa", label: "Drying line" };
  const series = load<Series>(holeFixture);
  const column = series.series["climate.temp_avg"];
  series.series = { [south.key]: column, [line.key]: column };
  const { plot } = await mount({ series, metrics: [line, south], unit: "kPa", reference: [line.key] });
  expect(plot.opts.series.slice(1).map((item) => [item.label, item.stroke, item.width])).toEqual([["Drying line", TOKENS["--accent"], 1.5], ["South VPD", TOKENS["--c-vpd"], 2]]);
  expect(plot.opts.series[1].dash).toBeTruthy();
  expect(plot.opts.series[2].dash ?? null).toBeNull();
});

test("a caller's note goes with its series", async () => {
  const south = { ...metric("climate.vpd_avg"), key: "climate.vpd_south", label: "South VPD" };
  const series = load<Series>(holeFixture);
  series.series = { [south.key]: series.series["climate.temp_avg"] };
  const notes = [{ text: "A note on the panel" }];
  const { plot, container } = await mount({ series, metrics: [south], unit: "kPa", notes });
  expect(plot.opts.series.slice(1).map((item) => [item.label, item.stroke, item.dash ?? null])).toEqual([["South VPD", TOKENS["--c-vpd"], null]]);
  expect([...container.querySelectorAll(".chart-notes li")].map((node) => node.textContent)).toContain("A note on the panel");
});

test("an outdoor line is 1.5 px dashed in the outdoor token, its dash scaled by the device pixel ratio", async () => {
  MockPlot.pxRatio = 2;
  try {
    const outdoor = metric("climate.outdoor_temp_f");
    const series = load<Series>(holeFixture);
    series.series = { [outdoor.key]: series.series["climate.temp_avg"] };
    const { plot } = await mount({ series, metrics: [outdoor], unit: outdoor.unit });
    expect([plot.opts.series[1].stroke, plot.opts.series[1].width, plot.opts.series[1].dash]).toEqual([TOKENS["--c-outdoor"], 1.5, [12, 8]]);
  } finally {
    MockPlot.pxRatio = 1;
  }
});
