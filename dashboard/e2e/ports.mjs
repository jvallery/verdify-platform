// SPDX-License-Identifier: MIT
/**
 * The browser suite's ports: the fixture ingress (the browser's base URL), the fixture API, the BFF, and the closed port
 * OIDC_ISSUER names, so sign-in reads unavailable. The suite runs WORKERS tests at once, and each Playwright worker has
 * its own three servers (`playwright.config.ts`), because one fixture API holds one state: a test's control call resets
 * the requests, writes and keys every other test on that API would read.
 */
export const BASE_PORTS = { ingress: 4173, api: 4174, web: 4175, oidc: 4179 };
/** Tests, and so browsers, at once: what the CI job has the CPU and memory for. */
export const WORKERS = 3;
/** From one worker's ports to the next worker's: more than BASE_PORTS span. */
const WORKER_PORT_STEP = 10;

/**
 * The ports of one worker, counted from 0; without an argument, this process's own. Playwright sets TEST_PARALLEL_INDEX
 * in a worker before that worker loads the config and the specs, and a worker that replaces one keeps its number.
 * @param {number} [worker]
 * @returns {{ ingress: number, api: number, web: number, oidc: number }}
 */
export function suitePorts(worker = Number(process.env.TEST_PARALLEL_INDEX ?? 0)) {
  const offset = worker * WORKER_PORT_STEP;
  return {
    ingress: BASE_PORTS.ingress + offset, api: BASE_PORTS.api + offset, web: BASE_PORTS.web + offset, oidc: BASE_PORTS.oidc + offset,
  };
}
