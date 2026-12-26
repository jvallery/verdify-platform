// @vitest-environment jsdom
// SPDX-License-Identifier: MIT
import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { ToastProvider } from "../components/toast";
import { requests, startFixtureApi, stopFixtureApi } from "./test-fixture-api";
import { useCommand, useCropWrite, useProgramWrite, useStop } from "./writes";

afterEach(() => { cleanup(); stopFixtureApi(); });
function renderWrite<T>(useWrite: () => T) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return renderHook(useWrite, {
    wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}><ToastProvider>{children}</ToastProvider></QueryClientProvider>,
  });
}
const harvest = () => renderWrite(() => useCropWrite("API-CROP-09"));
const body = { weight_kg: 0.5, final: false };

test.each(["lost answer", "timeout", "5xx", "unreadable answer"])("an unchanged harvest after %s reuses its key; an accepted new harvest gets a new key", async (failure) => {
  const api = startFixtureApi({ fixture: "crops-planted" });
  const original = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementationOnce(async (...args) => {
    // The write reached the server; only its answer was lost or damaged.
    await original(...args);
    if (failure === "lost answer") throw new TypeError("Connection lost");
    if (failure === "timeout") throw new DOMException("Timed out", "TimeoutError");
    if (failure === "unreadable answer") return { status: 200, ok: true, headers: new Headers(), json: async () => { throw new SyntaxError("Incomplete answer"); } } as unknown as Response;
    return { status: 503, ok: false, headers: new Headers(), json: async () => ({ status: 503, title: "Unavailable", code: "unavailable", retryable: true }) } as Response;
  });
  const { result } = harvest();
  await act(async () => { expect((await result.current.send({ planting_id: 16 }, body)).ok).toBe(false); });
  // Merely clearing the displayed error must not forget the uncertain intent.
  act(() => result.current.clearError());
  await act(async () => { expect(await result.current.send({ planting_id: 16 }, { final: false, weight_kg: 0.5 })).toMatchObject({ ok: true, replayed: true }); });
  await act(async () => { expect((await result.current.send({ planting_id: 16 }, body)).ok).toBe(true); });
  const [first, retry, next] = requests(api, "API-CROP-09");
  expect(retry.idempotency_key).toBe(first.idempotency_key);
  expect(next.idempotency_key).not.toBe(first.idempotency_key);
});

test.each(["body", "target"])("a changed %s after an unknown outcome starts a new intent", async (changed) => {
  const api = startFixtureApi({ fixture: "crops-planted" });
  const original = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementationOnce(async (...args) => { await original(...args); throw new TypeError("Connection lost"); });
  const { result } = harvest();
  await act(async () => { await result.current.send({ planting_id: 16 }, body); });
  await act(async () => { await result.current.send({ planting_id: changed === "target" ? 5 : 16 }, changed === "body" ? { ...body, weight_kg: 0.6 } : body); });
  const [first, next] = requests(api, "API-CROP-09");
  expect(next.idempotency_key).not.toBe(first.idempotency_key);
});

test("a known refusal allows a new request with the same body and a new key", async () => {
  const api = startFixtureApi({ fixture: "crops-planted", fail: { "API-CROP-09": 422 } });
  const { result } = harvest();
  await act(async () => { expect((await result.current.send({ planting_id: 16 }, body)).ok).toBe(false); });
  await act(async () => { expect((await result.current.send({ planting_id: 16 }, body)).ok).toBe(false); });
  const [first, next] = requests(api, "API-CROP-09");
  expect(next.idempotency_key).not.toBe(first.idempotency_key);
});

test.each([401, 403, 429])("a %s on a retry does not decide the earlier harvest's unknown outcome", async (status) => {
  const api = startFixtureApi({ fixture: "crops-planted" });
  const original = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementationOnce(async (...args) => { await original(...args); throw new TypeError("Connection lost"); });
  const { result } = harvest();
  await act(async () => { await result.current.send({ planting_id: 16 }, body); });
  vi.mocked(fetch).mockImplementationOnce(async () => ({ status, ok: false, headers: new Headers(), json: async () => ({ status, title: "Refused", code: "forbidden", retryable: false }) }) as Response);
  await act(async () => { expect((await result.current.send({ planting_id: 16 }, body)).ok).toBe(false); });
  await act(async () => { expect(await result.current.send({ planting_id: 16 }, body)).toMatchObject({ ok: true, replayed: true }); });
  const [first, retry] = requests(api, "API-CROP-09");
  expect(retry.idempotency_key).toBe(first.idempotency_key);
  const keys = vi.mocked(fetch).mock.calls.map(([, init]) => new Headers(init?.headers).get("Idempotency-Key"));
  expect(keys).toEqual([first.idempotency_key, first.idempotency_key, first.idempotency_key]);
});

test("a second light press after a stored 503 gets a fresh key", async () => {
  const api = startFixtureApi({ fail: { "API-20": 503 } });
  const { result } = renderWrite(() => useCommand({ operation: "API-20", readback: null }));
  for (let press = 0; press < 2; press++) await act(async () => { await result.current.send({ light: "main", state: "on" }, undefined); });
  const [first, next] = requests(api, "API-20");
  expect(next.idempotency_key).not.toBe(first.idempotency_key);
});

test("a deliberate restart after a lost answer is a new command", async () => {
  const api = startFixtureApi();
  const original = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementationOnce(async (...args) => { await original(...args); throw new TypeError("Connection lost"); });
  const { result } = renderWrite(() => useCommand({ operation: "API-IRR-12", readback: null }));
  await act(async () => { await result.current.send({}, { kind: "restart" }); });
  await act(async () => { expect((await result.current.send({}, { kind: "restart" })).ok).toBe(true); });
  const [first, next] = requests(api, "API-IRR-12");
  expect(next.idempotency_key).not.toBe(first.idempotency_key);
});

test("Stop remains a fresh request on every press after an unknown outcome", async () => {
  const api = startFixtureApi({ fail: { "API-IRR-07": 503 } });
  const { result } = renderWrite(useStop);
  for (let press = 0; press < 2; press++) await act(async () => { await result.current.stop(); });
  const [first, next] = requests(api, "API-IRR-07");
  expect(next.idempotency_key).not.toBe(first.idempotency_key);
});

test("a line edit after a lost answer can reassert its state", async () => {
  const api = startFixtureApi();
  const original = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementationOnce(async (...args) => { await original(...args); throw new TypeError("Connection lost"); });
  const { result } = renderWrite(() => useProgramWrite("API-IRR-08"));
  await act(async () => { await result.current.send({ line_id: "L01" }, { enabled: false }); });
  await act(async () => { await result.current.send({ line_id: "L01" }, { enabled: false }); });
  const [first, next] = requests(api, "API-IRR-08");
  expect(next.idempotency_key).not.toBe(first.idempotency_key);
});

test("schedule creation reuses its key after a lost answer", async () => {
  const api = startFixtureApi();
  const original = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementationOnce(async (...args) => { await original(...args); throw new TypeError("Connection lost"); });
  const { result } = renderWrite(() => useProgramWrite("API-IRR-03"));
  const schedule = { line_id: "L01", days: ["mon"], start: { kind: "clock", clock: "14:00" }, on_s: 60 } as const;
  await act(async () => { await result.current.send({}, schedule); });
  await act(async () => { expect(await result.current.send({}, schedule)).toMatchObject({ ok: true, replayed: true }); });
  const [first, retry] = requests(api, "API-IRR-03");
  expect(retry.idempotency_key).toBe(first.idempotency_key);
});
