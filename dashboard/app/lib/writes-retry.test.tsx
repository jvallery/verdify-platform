// @vitest-environment jsdom
// SPDX-License-Identifier: MIT
import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { requests, startFixtureApi, stopFixtureApi } from "./test-fixture-api";
import { useCropWrite } from "./writes";

afterEach(() => { cleanup(); stopFixtureApi(); });
function harvest() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return renderHook(() => useCropWrite("API-CROP-09"), {
    wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
  });
}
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
