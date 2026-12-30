// @vitest-environment jsdom
// SPDX-License-Identifier: MIT
// The planting drawer's v2 additions against #1122's fixture API in process: a note on the planting (API-CROP-12, C-12)
// listed in its history, the weekly check (API-CROP-13, C-13) and the expected harvest in the edit form (API-CROP-11,
// C-11). A viewer gets no form.
import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import { text } from "../test-render";
import { OPERATOR, advance, renderWithApi, requests, startFixtureApi, stopFixtureApi, writes, type FixtureApi } from "../../lib/test-fixture-api";
import { PlantDrawer, PlantingDrawer, type PlantingMode } from "./drawers";

afterEach(() => { cleanup(); stopFixtureApi(); });

/** Lettuce · Butterhead on rail A in `crops-planted`. */
const LETTUCE = 16;
/** The planting with eight weekly checks in `crops-planted`, 8 plants alive in the newest. */
const CHECKED = 5;

test("a cleared planting total stays blank and a cleared date prevents a write", async () => {
  const api = startFixtureApi({ fixture: "crops-planted" });
  renderWithApi(<PlantDrawer positions={["EAST-HYDRO-41"]} cellCount={1} template={null} onClose={() => {}} onSaved={() => {}} />);
  await advance(10);
  fireEvent.change(screen.getByLabelText("Crop"), { target: { value: "Lettuce" } });
  const total = screen.getByLabelText("Plants in all (optional)") as HTMLInputElement;
  expect(total.value).toBe("1");
  fireEvent.change(total, { target: { value: "" } });
  expect(total.value).toBe("");
  fireEvent.change(screen.getByLabelText("Planted"), { target: { value: "" } });
  fireEvent.click(screen.getByRole("button", { name: "Save planting" }));
  await advance(10);
  expect(screen.getByText("Choose the planted date")).toBeTruthy();
  expect(writes(api)).toEqual([]);
  fireEvent.change(screen.getByLabelText("Planted"), { target: { value: "2026-11-01" } });
  fireEvent.click(screen.getByRole("button", { name: "Save planting" }));
  await advance(10);
  expect(writes(api)).toHaveLength(1);
  expect(writes(api)[0].body).not.toHaveProperty("count");
  expect(writes(api)[0].body).toHaveProperty("planted_at", "2026-11-01");
});

async function open(mode: PlantingMode | null = null, session = OPERATOR, id = LETTUCE, prepare: (api: FixtureApi) => void = () => {}) {
  const api = startFixtureApi({ fixture: "crops-planted" });
  prepare(api);
  renderWithApi(<PlantingDrawer id={id} mode={mode} setMode={() => {}} onClose={() => {}} />, session, `/crops?planting=${id}`);
  await advance(10);
  await advance(10);
  return api;
}

test("an operator adds a note: one API-CROP-12 with the text, and the note appears in the planting's history", async () => {
  const api = await open();
  const field = screen.getByRole("textbox", { name: "Add a note" });
  fireEvent.click(screen.getByRole("button", { name: "Save note" }));
  expect(text(document.querySelector(".crop-note"))).toContain("Write the note first");
  expect(writes(api)).toEqual([]);
  fireEvent.change(field, { target: { value: "  New leaves on rail A  " } });
  fireEvent.click(screen.getByRole("button", { name: "Save note" }));
  await advance(10);
  await advance(10);
  const sent = writes(api);
  expect(sent.map((row) => row.operationId)).toEqual(["API-CROP-12"]);
  expect(sent[0].path).toMatch(new RegExp(`/crops/plantings/${LETTUCE}/notes$`));
  expect(sent[0].body).toEqual({ note: "New leaves on rail A" });
  expect((field as HTMLTextAreaElement).value).toBe("");
  const history = screen.getByRole("list", { name: "Planting history" });
  expect(within(history).getAllByRole("listitem").map(text).some((line) => /Note · New leaves on rail A/.test(line))).toBe(true);
});

const weeks = () => within(screen.getByRole("table", { name: /^The weekly checks/ })).getAllByRole("row").slice(1).map((row) => [...row.children].map(text));

test("a weekly check is three taps: the number is there, then growth, trend and Save", async () => {
  const api = await open(null, OPERATOR, CHECKED);
  expect(weeks()).toHaveLength(8);
  expect((screen.getByRole("textbox", { name: "Plants alive" }) as HTMLInputElement).value).toBe("8");
  fireEvent.click(screen.getByRole("button", { name: "Yes" }));
  fireEvent.click(screen.getByRole("button", { name: "Worse" }));
  fireEvent.click(screen.getByRole("button", { name: "Save check" }));
  await advance(10);
  await advance(10);
  const sent = writes(api);
  expect(sent.map((row) => [row.operationId, row.body])).toEqual([["API-CROP-13", { alive: 8, new_growth: true, trend: "worse" }]]);
  expect(sent[0].path).toMatch(new RegExp(`/crops/plantings/${CHECKED}/checks$`));
  expect(sent[0].idempotency_key).toBeTruthy();
  expect(weeks()[0]).toEqual(["2 Nov", "8", "Yes", "Worse"]);
  // The next check starts with no answer chosen, and the history names the person.
  expect(screen.getByRole("button", { name: "Worse" }).getAttribute("aria-pressed")).toBe("false");
  expect(within(screen.getByRole("list", { name: "Planting history" })).getAllByRole("listitem").map(text)[0]).toMatch(/Weekly check · jason$/);
});

test("a check with something missing says what, beside it, and sends nothing", async () => {
  const api = await open();
  fireEvent.change(screen.getByRole("textbox", { name: "Plants alive" }), { target: { value: "" } });
  fireEvent.click(screen.getByRole("button", { name: "Save check" }));
  expect([...document.querySelectorAll(".crop-check [role=alert]")].map(text)).toEqual(["A whole number", "Choose yes or no", "Choose better, same or worse"]);
  expect(writes(api)).toEqual([]);
  expect(screen.getByText("No check in the last eight weeks.")).toBeTruthy();
});

test("an API older than the route sends no checks: no form and no table", async () => {
  await open(null, OPERATOR, CHECKED, (api) => {
    const respond = api.respond;
    api.respond = (request) => {
      const answer = respond(request);
      delete answer.body?.checks;
      return answer;
    };
  });
  expect(screen.getByRole("button", { name: "Save note" })).toBeTruthy();
  expect(screen.queryByRole("heading", { name: "Weekly check" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Save check" })).toBeNull();
});

test("a viewer reads the weekly checks with no form", async () => {
  await open(null, { role: "viewer", writesEnabled: true }, CHECKED);
  expect(weeks()).toHaveLength(8);
  expect(screen.queryByRole("textbox", { name: "Plants alive" })).toBeNull();
  expect(screen.queryByRole("button", { name: /Save check|Yes|Better/ })).toBeNull();
});

test("a viewer reads the history with no note field and no write button", async () => {
  await open(null, { role: "viewer", writesEnabled: true });
  expect(screen.getByRole("heading", { name: "History" })).toBeTruthy();
  expect(screen.queryByRole("textbox", { name: "Add a note" })).toBeNull();
  expect(screen.queryByRole("button", { name: /Save note|Move…|Harvest…|Remove…|Edit…/ })).toBeNull();
});

test("the edit form takes the expected harvest and sends only what changed", async () => {
  const api = await open("edit");
  const harvest = screen.getByLabelText("Expected harvest (optional)");
  expect(harvest.getAttribute("type")).toBe("date");
  fireEvent.change(harvest, { target: { value: "2026-12-15" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await advance(10);
  const sent = writes(api);
  expect(sent.map((row) => row.operationId)).toEqual(["API-CROP-11"]);
  expect(sent[0].body).toEqual({ expected_harvest: "2026-12-15" });
});

test("the edit form leaves alone what somebody else changed while it was open", async () => {
  const api = await open("edit");
  const theirs = api.respond({ method: "PATCH", url: `/v1/crops/plantings/${LETTUCE}`, headers: { "idempotency-key": crypto.randomUUID() },
    body: { variety: "Buttercrunch", count: 3, stage: "fruiting", notes: "Moved to the light" } });
  expect(theirs.status).toBe(200);
  const reads = requests(api, "API-CROP-03").length;
  await advance(60_000);
  await advance(10);
  // The planting behind the form has been read again, with the other person's values.
  expect(requests(api, "API-CROP-03").length).toBeGreaterThan(reads);
  fireEvent.change(screen.getByLabelText("Expected harvest (optional)"), { target: { value: "2026-12-15" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await advance(10);
  expect(writes(api).slice(1).map((row) => [row.operationId, row.body])).toEqual([["API-CROP-11", { expected_harvest: "2026-12-15" }]]);
});
