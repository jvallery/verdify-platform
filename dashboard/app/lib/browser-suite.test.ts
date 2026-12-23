// SPDX-License-Identifier: MIT
// How `pnpm test:browser` runs the browser suite (#1308): the servers of each Playwright worker, and the reporter that
// names a failure as it happens. The suite itself runs only in the in-cluster CI image.
import { join } from "node:path";
import { afterEach, expect, test, vi } from "vitest";
import { failureLines } from "../../e2e/failure-reporter";
import { BASE_PORTS, WORKERS, suitePorts } from "../../e2e/ports.mjs";

afterEach(() => { vi.unstubAllEnvs(); });

/** playwright.config.ts as one worker reads it, or as Playwright's main process does, which has no number. */
async function configOf(worker?: number) {
  vi.resetModules();
  vi.stubEnv("TEST_PARALLEL_INDEX", worker === undefined ? undefined : String(worker));
  return (await import("../../playwright.config")).default;
}

test("each worker has its own ports, the closed sign-in port included, and finds them by the number Playwright gives it", () => {
  const all = Array.from({ length: WORKERS }, (_, worker) => suitePorts(worker));
  expect(all[0]).toEqual(BASE_PORTS);
  expect(all[2]).toEqual({ ingress: 4193, api: 4194, web: 4195, oidc: 4199 });
  expect(new Set(all.flatMap((ports) => Object.values(ports))).size).toBe(WORKERS * 4);
  for (const [worker, ports] of all.entries()) {
    vi.stubEnv("TEST_PARALLEL_INDEX", String(worker));
    expect(suitePorts()).toEqual(ports);
  }
});

test("the run starts three servers for each worker, and a worker's browser reaches one fixture API that no other worker uses", async () => {
  const { webServer, workers } = await configOf();
  const servers = [webServer ?? []].flat();
  expect(workers).toBe(WORKERS);
  expect(servers).toHaveLength(WORKERS * 3);
  const envOf = (port: number) => servers.find((server) => server.url === `http://localhost:${port}/healthz`)?.env;
  for (let worker = 0; worker < WORKERS; worker += 1) {
    const { use } = await configOf(worker);
    const { ingress, api, web } = suitePorts(worker);
    expect(use?.baseURL).toBe(`http://localhost:${ingress}`);
    expect(envOf(ingress)).toMatchObject({ INGRESS_PORT: String(ingress), FIXTURE_API_PORT: String(api), WEB_PORT: String(web) });
    expect(envOf(web)).toMatchObject({ PORT: String(web), OPERATOR_API_URL: `http://localhost:${api}` });
    expect(envOf(api)).toMatchObject({ FIXTURE_API_PORT: String(api) });
  }
});

test("a failure names its project, file:line, title and status, then its first error without colour codes and where it was thrown", () => {
  const file = join(process.cwd(), "e2e/now.spec.ts");
  const red = `${String.fromCharCode(27)}[31m`, plain = `${String.fromCharCode(27)}[39m`;
  const lines = failureLines({ project: "chromium", title: "in band at 360 × 740", location: { file, line: 21, column: 1 } }, {
    status: "timedOut", duration: 30_150,
    errors: [
      { message: `Test timeout of 30000ms exceeded.` },
      { message: `Error: ${red}page.waitForResponse${plain}: Test timeout\nCall log: …`, location: { file, line: 155, column: 7 } },
    ],
  });
  expect(lines).toEqual([
    "✘ FAILED [chromium] e2e/now.spec.ts:21 › in band at 360 × 740 (timedOut, 30.1s)",
    "    Test timeout of 30000ms exceeded.",
    "    then: Error: page.waitForResponse: Test timeout (e2e/now.spec.ts:155:7)",
  ]);
  const failed = failureLines({ project: "webkit", title: "t", location: { file, line: 3, column: 1 } }, {
    status: "failed", duration: 1200, errors: [{ message: `expect(${red}locator${plain}).toHaveText(expected)\nExpected: "All OK"`, location: { file, line: 25, column: 9 } }],
  });
  expect(failed).toEqual(["✘ FAILED [webkit] e2e/now.spec.ts:3 › t (failed, 1.2s)", "    expect(locator).toHaveText(expected)", "    Expected: \"All OK\"", "    at e2e/now.spec.ts:25:9"]);
});
