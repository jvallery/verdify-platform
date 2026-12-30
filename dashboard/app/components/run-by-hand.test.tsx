// @vitest-environment jsdom
// SPDX-License-Identifier: MIT
// Run by hand (dashboard v2 screens §1 block 5) in the shell against the fixture API in process: each run's one
// API-IRR-12 with no dialog, what runs from API-02 `overrides` alone with its time left and Stop, the protection-limit
// line, the 15-minute fan cap with no temperature reading, the words before the irrigation firmware, viewers and changes
// off; and Restart controller, exported for the Controller page. The clock is 10:42 America/Denver on 2026-11-02.
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createRoutesStub } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import { NOW, advance, requests, startFixtureApi, stopFixtureApi, writes, type FixtureOptions } from "../lib/test-fixture-api";
import { AppShell } from "./app-shell";
import { FAN_CAP_TEXT, RUNS_ARRIVE_TEXT, RUNS_UNKNOWN, RUN_STOP_UNKNOWN, RestartController, RunByHand, limitText, noTemperature, runWords } from "./run-by-hand";
import { text } from "./test-render";

afterEach(() => { cleanup(); stopFixtureApi(); vi.unstubAllGlobals(); });

function Page() {
  return <><RunByHand /><RestartController /></>;
}
async function open(options: FixtureOptions = {}) {
  const api = startFixtureApi(options);
  const Stub = createRoutesStub([{ path: "/", Component: () => <AppShell build="fedcba9876543210fedcba9876543210fedcba98" authError={null} />, children: [{ path: "equipment", Component: Page }] }]);
  render(<Stub initialEntries={["/equipment"]} />);
  await advance(0);
  return api;
}
const readBack = async (ms: number) => { await advance(ms); await advance(1); };
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const button = (name: string | RegExp) => screen.queryByRole("button", { name });
const left = () => [...document.querySelectorAll("#run-by-hand [data-run-left]")].map((node) => text(node));
const panelButtons = () => [...document.querySelectorAll<HTMLButtonElement>("#run-by-hand [data-write-control]")];
const iso = (ms: number) => new Date(ms).toISOString();
const run = (fields: Partial<Parameters<typeof runWords>[0]>) => ({ kind: "fans" as const, since: iso(NOW - 60_000), ends_at: null, held_reason: null, ...fields });
const plain = (value: string) => value.replaceAll(" ", " ");

test("a running run in words: its time left, the name alone with no end, and why the controller holds it off", () => {
  expect(plain(runWords(run({ ends_at: iso(NOW + 12 * 60_000) }), NOW))).toBe("Run the fans · 12 min left");
  expect(runWords(run({}), NOW)).toBe("Run the fans");
  expect(runWords(run({ ends_at: iso(NOW - 60_000) }), NOW)).toBe("Run the fans");
  expect(plain(runWords(run({ kind: "vent_bypass", ends_at: iso(NOW + 600_000) }), NOW))).toBe("Circulate · 10 min left");
  expect(runWords(run({ kind: "humidify", held_reason: "occupancy" }), NOW)).toBe("Humidify held off: someone inside");
  expect(runWords(run({ kind: "humidify", held_reason: "new_reason" }), NOW)).toBe("Humidify held off: new_reason");
});

test("the protection limits from the law's timing, and the fan cap only without a temperature reading", () => {
  expect(plain(limitText(null))).toBe("The hot limit (100 °F) and the cold limit (40 °F) end any run by hand.");
  expect(plain(limitText({ hot_limit_f: 98, cold_limit_f: 42 }))).toBe("The hot limit (98 °F) and the cold limit (42 °F) end any run by hand.");
  const reading = { value: 64.8, observed_at: iso(NOW), reason: null };
  const now = { law: null, indoor: { temp_f: reading, rh_pct: reading, vpd_kpa: reading } };
  expect(noTemperature(now, null)).toBe(false);
  expect(noTemperature(now, "no_temperature")).toBe(true);
  expect(noTemperature({ ...now, indoor: { ...now.indoor, temp_f: { value: null, observed_at: null, reason: "No reading" } } }, null)).toBe(true);
  expect(noTemperature(null, null)).toBe(false);
});

test("Run the fans: one {kind, minutes} with no dialog; the time left and Stop show once the controller reads it back", async () => {
  const api = await open({ fixture: "burst-readback-late" });
  expect(text(document.querySelector("[data-runs=none]"))).toBe("Nothing is running by hand.");
  expect(panelButtons().map((node) => text(node))).toEqual(["Run the fans, 15 min", "Humidify, 5 min", "Circulate, 10 min"]);
  press(/^Run the fans/);
  expect(document.querySelector("dialog")).toBeNull();
  await advance(0);
  expect(writes(api)).toEqual([expect.objectContaining({ method: "POST", operationId: "API-IRR-12", body: { kind: "fans", minutes: 15 } })]);
  expect(text(document.querySelector("[data-run=fans] .state-note"))).toBe("Waiting for the controller");
  await readBack(5000);
  expect(left()).toEqual([]);
  await readBack(4999);
  expect(left().map(plain)).toEqual(["Run the fans · 15 min left"]);
  expect(button("Stop: Run the fans")).not.toBeNull();
  expect(writes(api)).toHaveLength(1);
});

test("Stop sends one {kind: clear} and its readback reads nothing running", async () => {
  const api = await open({ fixture: "push-button-burst" });
  expect(left()).toEqual(["Run the fans"]);
  press("Stop: Run the fans");
  await advance(0);
  expect(writes(api)).toEqual([expect.objectContaining({ operationId: "API-IRR-12", body: { kind: "clear" } })]);
  await readBack(5000);
  expect(left()).toEqual([]);
  expect(text(document.querySelector("[data-runs=none]"))).toBe("Nothing is running by hand.");
});

test("the protection-limit line always; the fan cap only with no temperature reading", async () => {
  await open();
  expect(plain(text(document.querySelector("[data-runs=limits]")))).toBe("The hot limit (100 °F) and the cold limit (40 °F) end any run by hand. When a run ends the controller goes back to the law.");
  expect(document.querySelector("[data-runs=no-temperature]")).toBeNull();
  cleanup(); stopFixtureApi();
  // The law refuses drying for want of a temperature reading: a fan run is capped, from the next API-02 on.
  await open();
  const fetcher = globalThis.fetch as (input: string, init?: RequestInit) => Promise<Response>;
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    const answer = await fetcher(input, init);
    if (input !== "/api/v1/now") return answer;
    const body = await answer.json() as { law: Record<string, unknown> };
    body.law = { ...body.law, drying: "not_wanted", drying_refused_reason: "no_temperature" };
    return { ...answer, headers: answer.headers, json: async () => body } as unknown as Response;
  }));
  await readBack(15_000);
  expect(text(document.querySelector("[data-runs=no-temperature]"))).toBe(FAN_CAP_TEXT);
});

test("while the controller is not reporting what runs reads unknown, never none, and Stop stays", async () => {
  await open({ fixture: "controller-not-reporting" });
  expect(text(document.querySelector("[data-runs=unknown]"))).toBe(RUNS_UNKNOWN);
  expect(document.querySelector("[data-runs=none]")).toBeNull();
  expect(button("Stop every run by hand")).not.toBeNull();
});

test("before the irrigation firmware: the words that runs arrive with it, no button, and what runs still shows", async () => {
  await open({ fixture: ["push-button-burst", "before-engine"] });
  expect(text(document.querySelector("[data-arrives=runs]"))).toBe(RUNS_ARRIVE_TEXT);
  expect(panelButtons()).toHaveLength(0);
  expect(left()).toEqual(["Run the fans"]);
});

test("a viewer reads what runs with no control; with changes off every control is disabled and nothing is sent", async () => {
  await open({ fixture: ["push-button-burst", "viewer-session"] });
  expect(left()).toEqual(["Run the fans"]);
  expect(document.querySelectorAll("#run-by-hand button")).toHaveLength(0);
  expect(document.querySelectorAll("[data-write-control]")).toHaveLength(0);
  cleanup(); stopFixtureApi();
  // Stop stays live with changes switched off, as Stop all water does; starting a run does not.
  const api = await open({ fixture: ["writes-off", "push-button-burst"] });
  expect(panelButtons().map((control) => [text(control), control.disabled])).toEqual([["Stop: Run the fans", false], ["Humidify, 5 min", true], ["Circulate, 10 min", true]]);
  expect(writes(api)).toEqual([]);
  press("Stop: Run the fans");
  await advance(0);
  expect(writes(api)).toEqual([expect.objectContaining({ operationId: "API-IRR-12", body: { kind: "clear" } })]);
  await readBack(5000);
  expect(left()).toEqual([]);
});

/** From now on these paths answer 503, until the returned function is called. */
function failReads(...paths: string[]) {
  const fetcher = globalThis.fetch as (input: string, init?: RequestInit) => Promise<Response>;
  let failing = true;
  vi.stubGlobal("fetch", vi.fn(async (input: string, init: RequestInit = {}) => {
    if (failing && paths.includes(input)) throw new TypeError("Failed to fetch");
    return fetcher(input, init);
  }));
  return () => { failing = false; };
}
const old = () => text(document.querySelector("[data-runs=old] .fault"));

test("a poll that fails after a good one keeps what runs, marked as old, with its Stop and Retry", async () => {
  await open({ fixture: "push-button-burst" });
  const recover = failReads("/api/v1/now");
  await readBack(15_000);
  expect(old()).toBe("Couldn't read what runs by hand now. This is from 10:42 and may be old.");
  expect(left()).toEqual(["Run the fans"]);
  expect(button("Stop: Run the fans")?.hasAttribute("disabled")).toBe(false);
  // Down for longer: the last answer still stands, and so does Stop.
  await readBack(60_000);
  expect(button("Stop: Run the fans")).not.toBeNull();
  recover();
  press("Retry");
  await advance(0);
  expect(document.querySelector("[data-runs=old]")).toBeNull();
});

test("a failed poll after \"nothing runs\" no longer says so, and Stop is offered", async () => {
  await open();
  failReads("/api/v1/now");
  await readBack(15_000);
  expect(document.querySelector("[data-runs=none]")).toBeNull();
  expect(old()).toContain("may be old");
  expect(button("Stop every run by hand")).not.toBeNull();
});

test("a failed engine read after a good one hides neither the runs nor Stop", async () => {
  await open({ fixture: "push-button-burst" });
  const recover = failReads("/api/v1/irrigation");
  await readBack(60_000);
  expect(old()).toContain("Couldn't read the irrigation firmware's state.");
  expect(button("Stop: Run the fans")).not.toBeNull();
  recover();
  press("Retry");
  await advance(0);
  expect(document.querySelector("[data-runs=old]")).toBeNull();
});

// ---- Stop when something fails: `AbortSignal.timeout` runs on the fake clock, and a hung request ends with its signal.
function fakeAbortTimeouts() {
  vi.spyOn(AbortSignal, "timeout").mockImplementation((ms) => {
    const controller = new AbortController();
    setTimeout(() => controller.abort(new DOMException("The operation timed out.", "TimeoutError")), ms);
    return controller.signal;
  });
}
type Answer = "hang" | number | "pass";
/** Answers the clear (`post`) and, once it was pressed, the reads of API-02 (`read`) as told. */
function intercept(rules: { post: Answer; read: Answer }) {
  const next = globalThis.fetch as (input: string, init?: RequestInit) => Promise<Response>;
  let pressed = false;
  vi.stubGlobal("fetch", vi.fn((input: string, init: RequestInit = {}) => {
    const post = init.method === "POST";
    pressed ||= post;
    const rule = post ? rules.post : pressed && input === "/api/v1/now" ? rules.read : "pass";
    if (rule === "pass") return next(input, init);
    if (rule === "hang") return new Promise<Response>((_resolve, reject) => { init.signal?.addEventListener("abort", () => reject(init.signal?.reason as Error)); });
    return Promise.resolve({ status: rule, ok: false, type: "basic", headers: new Headers(), json: async () => ({ type: "about:blank", title: "No", status: rule, code: rule === 403 ? "forbidden" : "unavailable", detail: "Refused in words", retryable: false }) } as unknown as Response);
  }));
  return rules;
}
const note = () => text(document.querySelector(".run-stop [role=alert]"));

test("Stop that hangs or gets a 5xx reads not known, and a second press works; a refusal reads its own words", async () => {
  fakeAbortTimeouts();
  for (const [post, wait, expected] of [["hang", 8000, RUN_STOP_UNKNOWN], [503, 0, RUN_STOP_UNKNOWN], [403, 0, "Refused in words"]] as const) {
    await open({ fixture: "push-button-burst" });
    const rules = intercept({ post, read: "pass" });
    press("Stop: Run the fans");
    await advance(wait);
    expect(note(), String(post)).toBe(expected);
    rules.post = "pass";
    press("Stop: Run the fans");
    await advance(0);
    await readBack(5000);
    expect(left(), String(post)).toEqual([]);
    cleanup(); stopFixtureApi();
  }
  vi.restoreAllMocks();
});

test("an empty list from stale controller data never reads as nothing running, after a Stop either", async () => {
  await open({ fixture: "push-button-burst" });
  const next = globalThis.fetch as (input: string, init?: RequestInit) => Promise<Response>;
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    const answer = await next(input, init);
    if (input !== "/api/v1/now") return answer;
    const now = await answer.json() as { freshness: { climate: object } };
    const body = { ...now, overrides: [], freshness: { ...now.freshness, climate: { ...now.freshness.climate, age_s: 300, stale: true } } };
    return { ...answer, headers: answer.headers, status: 200, ok: true, json: async () => body } as unknown as Response;
  }));
  press("Stop: Run the fans");
  await advance(0);
  await readBack(20_000);
  expect(document.querySelector("[data-runs=none]")).toBeNull();
  expect(text(document.querySelector("[data-runs=unknown]"))).toBe(RUNS_UNKNOWN);
  expect(button("Stop every run by hand")).not.toBeNull();
});

test("Stop whose reads hang reads not known within 20 s of the press", async () => {
  fakeAbortTimeouts();
  await open({ fixture: "push-button-burst" });
  intercept({ post: "pass", read: "hang" });
  press("Stop: Run the fans");
  await advance(0);
  expect(text(document.querySelector(".run-stop .state-note"))).toBe("Waiting for the controller");
  await advance(20_000);
  expect(note()).toBe(RUN_STOP_UNKNOWN);
  vi.restoreAllMocks();
});

test.each(["pending", "failed", "sent"])("Stop runs: %s without receipt proof stays not known after its row disappears", async (status) => {
  await open({ fixture: "push-button-burst" });
  const next = globalThis.fetch as (input: string, init?: RequestInit) => Promise<Response>;
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    const answer = await next(input, init);
    if (!input.includes("/irrigation/commands/")) return answer;
    const body = { ...await answer.json(), status, delivered_at: null, fail_reason: status === "failed" ? "expired" : null };
    return { ...answer, json: async () => body } as Response;
  }));
  press("Stop: Run the fans");
  await advance(0);
  await readBack(20_000);
  expect(left()).toEqual([]);
  expect(note()).toBe(RUN_STOP_UNKNOWN);
  expect(document.querySelector("[data-runs=none]")).toBeNull();
  expect(button("Stop every run by hand")).not.toBeNull();
});

/** The Stop's own readings, changed by `change`. */
function withReadings(change: (all: { equipment: string; state: string }[]) => object[]) {
  const next = globalThis.fetch as (input: string, init?: RequestInit) => Promise<Response>;
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    const answer = await next(input, init);
    if (!input.includes("/irrigation/commands/")) return answer;
    const got = await answer.json();
    return { ...answer, json: async () => ({ ...got, stop_readings: change(got.stop_readings) }) } as Response;
  }));
}

test.each([0, 14, 39, 59])("Stop runs %i s past the minute, with a climate row every 60 s: prompt OFF readings read nothing running", async (phase) => {
  await open({ fixture: "push-button-burst" });
  await advance(phase * 1000);
  press("Stop: Run the fans");
  await advance(0);
  await readBack(5000);
  expect(note()).toBeNull();
  expect(text(document.querySelector("[data-runs=none]"))).toBe("Nothing is running by hand.");
});

test.each(["unknown", "on", "missing"])("Stop runs: a run whose flag is %s stays not known though none is listed", async (state) => {
  await open({ fixture: "push-button-burst" });
  withReadings((all) => (state === "missing" ? all.slice(1) : all.map((item, index) => (index ? item : { ...item, state }))));
  press("Stop: Run the fans");
  await advance(0);
  await readBack(20_000);
  expect(left()).toEqual([]);
  expect(note()).toBe(RUN_STOP_UNKNOWN);
});

test("a failed engine read says so with Retry, offers no run, and what runs still shows", async () => {
  const api = await open({ fixture: "push-button-burst", fail: { "API-IRR-01": 503 } });
  expect(panelButtons()).toHaveLength(0);
  expect(text(document.querySelector("#run-by-hand .panel-error .fault"))).toBe("Can't tell whether the controller has the irrigation firmware yet.");
  expect(left()).toEqual(["Run the fans"]);
  const reads = requests(api, "API-IRR-01").length;
  press("Retry");
  await advance(0);
  expect(requests(api, "API-IRR-01")).toHaveLength(reads + 1);
});

test("Restart controller: one {kind: restart} with no dialog, Restart sent until the uptime drops", async () => {
  const api = await open({ fixture: "restart-uptime-reset" });
  const restart = () => document.querySelector<HTMLButtonElement>(".run-restart [data-write-control]")!;
  expect(restart().textContent).toBe("Restart controller");
  fireEvent.click(restart());
  expect(document.querySelector("dialog")).toBeNull();
  await advance(0);
  expect(writes(api)).toEqual([expect.objectContaining({ operationId: "API-IRR-12", body: { kind: "restart" } })]);
  expect([restart().textContent, restart().disabled]).toEqual(["Restart sent", true]);
  await readBack(5000);
  await readBack(10_000);
  expect([restart().textContent, restart().disabled]).toEqual(["Restart controller", false]);
  expect(text(document.querySelector(".run-restart .state-note"))).toBe("The controller restarted");
});
