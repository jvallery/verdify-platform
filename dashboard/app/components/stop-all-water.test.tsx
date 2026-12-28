// @vitest-environment jsdom
// SPDX-License-Identifier: MIT
// The one Stop all water (redesign §2.5): operators only, filled red, one tap, never disabled by the writes flag; compact
// reads "■ Stop all" on phones; a caller's own Stop control drives it when given.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, expect, test, vi } from "vitest";
import type { Session } from "../lib/session";
import { readKey } from "../lib/queries";
import { NOW_QUERY_KEY } from "../lib/shell";
import { FLUSH_NOTE, StopAllWater } from "./stop-all-water";
import { renderUi, text } from "./test-render";
import { ToastProvider } from "./toast";

afterEach(cleanup);
const mount = (ui: ReactElement, session: Partial<Session>) => renderUi(<QueryClientProvider client={new QueryClient()}><ToastProvider>{ui}</ToastProvider></QueryClientProvider>, session);
const button = () => screen.queryByRole("button", { name: "Stop all water" });

test("a viewer gets none", () => {
  mount(<StopAllWater />, { role: "viewer", writesEnabled: true });
  expect(button()).toBeNull();
  expect(document.querySelector("[data-write-control]")).toBeNull();
});

test("an operator's is filled red with its words, and stays live with changes switched off", () => {
  mount(<StopAllWater />, { role: "operator", writesEnabled: false });
  const stop = button()!;
  expect(stop.className).toBe("btn btn-stop stop-all-water");
  // The ■ is drawn, IBM Plex having none: a square in the button's colour beside the words.
  expect(text(stop)).toBe("Stop all water");
  expect(stop.querySelector("[aria-hidden=true]")?.className).toBe("glyph glyph-stop");
  expect(stop.hasAttribute("disabled")).toBe(false);
  expect(stop.getAttribute("data-write-control")).toBe("true");
});

test("compact hides the last word on phones (the stylesheet), wide is full width there; a caller's control is the one used", () => {
  const stop = vi.fn();
  mount(<StopAllWater compact wide control={{ stop, sending: false }} />, { role: "operator", writesEnabled: true });
  const shown = button()!;
  expect(shown.className).toBe("btn btn-stop btn-wide stop-all-water stop-all-water-compact");
  expect(text(shown.querySelector(".stop-all-water-word"))).toBe("water");
  // "Stop all" and "water" are one flex item, so the button's gap never doubles the space between them.
  expect(shown.querySelector(".stop-all-water-word")?.parentElement?.parentElement).toBe(shown);
  expect(shown.querySelector(".stop-all-water-word")?.parentElement?.textContent).toBe("Stop all water");
  fireEvent.click(shown);
  expect(stop).toHaveBeenCalledTimes(1);
  cleanup();
  mount(<StopAllWater control={{ stop, sending: true }} />, { role: "operator", writesEnabled: true });
  expect(text(screen.getByRole("button"))).toBe("Sending…");
  expect(screen.getByRole("button").hasAttribute("disabled")).toBe(true);
});

test.each([
  ["L02", "feed", true], ["L01", "prewet", true], ["L01", "flush", false], ["L01", "schedule", false], [null, null, false],
])("with %s open for %s the button says that a clean flush follows: %s", (line_id, cause, says) => {
  const client = new QueryClient();
  client.setQueryData(NOW_QUERY_KEY, { running: line_id ? [{ equipment: "valve", line_id, cause, since: null }] : [] });
  renderUi(<QueryClientProvider client={client}><ToastProvider><StopAllWater /></ToastProvider></QueryClientProvider>, { role: "operator", writesEnabled: true });
  const described = button()!.getAttribute("aria-describedby");
  expect(described !== null).toBe(says);
  if (described) expect(text(document.getElementById(described))).toBe(FLUSH_NOTE);
  else expect(screen.queryByText(FLUSH_NOTE)).toBeNull();
});

test("between two pulses of a feed no valve is open: the controller's run still says it, unless that answer is old", () => {
  const shown = (irrigationAt: number, running: { cause: string }[] = []) => {
    const client = new QueryClient();
    client.setQueryData(NOW_QUERY_KEY, { running }, { updatedAt: 1_000_000 });
    client.setQueryData(readKey("API-IRR-01"), { active_runs: [{ line_id: "L08", cause: "feed" }] }, { updatedAt: irrigationAt });
    renderUi(<QueryClientProvider client={client}><ToastProvider><StopAllWater /></ToastProvider></QueryClientProvider>, { role: "operator", writesEnabled: true });
    const note = screen.queryByText(FLUSH_NOTE);
    // No observer: an old answer still leaves the cache, so Stop's result never names a line from an hour ago.
    expect(client.getQueryCache().getAll().map((query) => query.getObserversCount())).toEqual([0, 0]);
    cleanup();
    return note !== null;
  };
  expect(shown(990_000)).toBe(true);
  expect(shown(900_000)).toBe(false);
  expect(shown(990_000, [{ cause: "flush" }]), "a newer API-02 shows the flush").toBe(false);
});

test("the words come and go with the answers", async () => {
  const client = new QueryClient();
  renderUi(<QueryClientProvider client={client}><ToastProvider><StopAllWater /></ToastProvider></QueryClientProvider>, { role: "operator", writesEnabled: true });
  expect(screen.queryByText(FLUSH_NOTE)).toBeNull();
  await act(async () => { client.setQueryData(NOW_QUERY_KEY, { running: [{ line_id: "L02", cause: "feed" }] }); await Promise.resolve(); });
  await waitFor(() => expect(screen.queryByText(FLUSH_NOTE)).not.toBeNull());
  await act(async () => { client.setQueryData(NOW_QUERY_KEY, { running: [{ line_id: "L01", cause: "flush" }] }); await Promise.resolve(); });
  await waitFor(() => expect(screen.queryByText(FLUSH_NOTE)).toBeNull());
});
