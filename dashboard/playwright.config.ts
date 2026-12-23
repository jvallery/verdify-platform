// SPDX-License-Identifier: MIT
import { defineConfig, devices } from "@playwright/test";
import { WORKERS, suitePorts } from "./e2e/ports.mjs";

// `pnpm test:browser` runs this suite, and each CI browser job its part of it (`--shard=g/G`, ci/gha/dashboard-checks.sh).
// Playwright hands the next test to the first free worker, so the workers end together whatever each test takes. Each
// worker has its own fixture API, BFF and ingress (`e2e/ports.mjs`), because one fixture API holds one state.

// Each server's env carries the flag #1122's fixture API and #1121's localhost exception key on. No value below is a
// secret: the BFF needs its settings to start, and no request here reaches Authentik or a real operator API. OIDC_ISSUER
// is a closed port on localhost, so /auth/login renders the sign-in-unavailable card.
const server = (command: string, port: number, env: Record<string, string>) => ({
  command, url: `http://localhost:${port}/healthz`, reuseExistingServer: false, timeout: 30_000, env: { ...env, DASHBOARD_CI_IN_CLUSTER: "1" },
});
/** One worker's three servers. */
function servers(worker: number) {
  const ports = suitePorts(worker);
  return [
    server("node e2e/fixture-api.mjs", ports.api, { FIXTURE_API_PORT: String(ports.api) }),
    server("node server.mjs", ports.web, {
      NODE_ENV: "production",
      PORT: String(ports.web),
      PUBLIC_ORIGIN: "https://dashboard.verdify.ai",
      OPERATOR_API_URL: `http://localhost:${ports.api}`,
      OPERATOR_API_TOKEN: "fixture-placeholder-operator-api-token",
      OIDC_ISSUER: `https://localhost:${ports.oidc}/application/o/verdify-dashboard/`,
      OIDC_CLIENT_ID: "verdify-dashboard-fixture",
      OIDC_CLIENT_SECRET: "fixture-placeholder-client-secret",
      COOKIE_SECRET: "fixture-placeholder-cookie-secret-32-characters",
    }),
    server("node e2e/fixture-ingress.mjs", ports.ingress, { INGRESS_PORT: String(ports.ingress), FIXTURE_API_PORT: String(ports.api), WEB_PORT: String(ports.web) }),
  ];
}

// CI has no graphics card, so the processor does WebKit's drawing (Mesa's llvmpipe): by default, for each page, with one
// thread for every processor of the machine. A single thread draws no slower, with less than half of the work. A browser
// gets this env instead of the process's own, so it holds both.
const oneDrawingThread = { ...process.env, LP_NUM_THREADS: "1" };

export default defineConfig({
  // forbidOnly: a stray test.only would otherwise pass the step having skipped every route but one.
  // fullyParallel makes each test its own unit, so the CI jobs and the workers split the suite by test, not by whole
  // file. A worker runs one test at a time against its one fixture state, and each test selects its fixture first.
  testDir: "./e2e", testMatch: "**/*.spec.ts", forbidOnly: true, fullyParallel: true, workers: WORKERS,
  // expect: the CI pod is shared and runs about five times slower than a laptop.
  timeout: 30_000, expect: { timeout: 10_000 }, retries: 0, outputDir: "../artifacts/playwright",
  // The failure reporter prints each failure as it happens, so a run the step's deadline kills still names them.
  reporter: [["list"], ["./e2e/failure-reporter.ts"], ["json", { outputFile: "../artifacts/playwright-results.json" }]],
  // Each worker reads this file again, so the port is the one of its own ingress.
  // No trace: recording one slows every test, and nothing would keep it, because CI uploads no files and deletes the job's
  // Pod. The failure reporter prints what failed. `--trace on` records one for a run whose files can be read.
  use: { baseURL: `http://localhost:${suitePorts().ingress}`, trace: "off" },
  projects: [
    { name: "chromium", use: { ...devices["Desktop Chrome"] } },
    // Phones run Safari: the 360 and 390 px checks and the viewer check run here too, tagged @webkit.
    { name: "webkit", use: { ...devices["Desktop Safari"], launchOptions: { env: oneDrawingThread } }, grep: /@webkit/ },
  ],
  webServer: Array.from({ length: WORKERS }, (_, worker) => servers(worker)).flat(),
});
