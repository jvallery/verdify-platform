// SPDX-License-Identifier: MIT
import request from "supertest";
import { afterEach, beforeEach, expect, test } from "vitest";
import { randomBytes } from "node:crypto";
import { setTimeout } from "node:timers";
import { readCookie, shortHash } from "./session.mjs";
import { SIGN_IN_REFUSALS } from "../app/lib/page-context.ts";
import { bffEnv, closedOrigin, HOST, newToken, SESSION_COOKIE, startBff, startOperatorApi } from "./test-stubs.mjs";

/** @type {ReturnType<typeof startBff>} */
let bff;
/** @type {Awaited<ReturnType<typeof startOperatorApi>>} */
let api;
beforeEach(async () => {
  api = await startOperatorApi();
  const closed = await closedOrigin();
  bff = startBff(bffEnv({ issuer: `${closed}/application/o/verdify-dashboard/`, api: api.url }));
});
afterEach(async () => { bff.app.locals.close(); await api.close(); });
const get = (/** @type {string} */ path, cookie = "") => request(bff.app).get(path).set("Host", HOST).set("Cookie", cookie);

test("anonymous GET / answers 302 to /auth/login?returnTo=%2F, and a page keeps its path and query", async () => {
  const home = await get("/");
  expect(home.status).toBe(302);
  expect(home.headers.location).toBe("/auth/login?returnTo=%2F");
  expect(home.text).toBe("");
  const head = await request(bff.app).head("/").set("Host", HOST);
  expect([head.status, head.headers.location]).toEqual([302, "/auth/login?returnTo=%2F"]);
  const water = await get("/water?line=L01&from=2026-11-01T06%3A00%3A00-07%3A00");
  expect(water.status).toBe(302);
  expect(water.headers.location).toBe(`/auth/login?returnTo=${encodeURIComponent("/water?line=L01&from=2026-11-01T06%3A00%3A00-07%3A00")}`);
  // A URL too long to carry as returnTo returns to /.
  expect((await get(`/graphs?${"q".repeat(2100)}`)).headers.location).toBe("/auth/login?returnTo=%2F");
  expect(bff.lines[0]).toEqual({ service: "verdify-dashboard-web", route: "/", status: 302, duration_ms: expect.any(Number), request_id: expect.any(String) });
  // Each line names the route template, a screen's included (#1124), never the query or returnTo.
  expect(bff.lines.map((line) => line.route)).toEqual(["/", "/", "/water", "/graphs"]);
  expect(JSON.stringify(bff.lines)).not.toMatch(/returnTo|L01|2026-11-01|qqq/);
});

test("a page whose encoded form would make /auth/login too long to serve returns to /", async () => {
  // 1,508 characters, under BFF-01's 2,048, but each "&" encodes to three, past the 4,096 that server.mjs serves.
  const crowded = await get(`/graphs?${"&".repeat(1500)}`);
  expect(crowded.status).toBe(302);
  expect(crowded.headers.location).toBe("/auth/login?returnTo=%2F");
  // /auth/login itself answers (503 here, with Authentik down), not 414.
  expect((await get(crowded.headers.location)).status).toBe(503);
});

test("a verified session cookie reaches the page; anything else goes to sign-in", async () => {
  const token = api.session();
  const page = await get("/", `theme=dark; ${SESSION_COOKIE}=${token}`);
  expect(page.status).toBe(200);
  expect(page.text).toContain("<h1>Now</h1>");
  for (const cookie of [`${SESSION_COOKIE}=${token.slice(1)}`, `${SESSION_COOKIE}=${token}A`, `${SESSION_COOKIE}=${token.slice(1)}+`, `${SESSION_COOKIE}=`, `x${SESSION_COOKIE}=${token}`, `${SESSION_COOKIE}_old=${token}`, `__Host-verdify_login=${token}`]) {
    expect((await get("/", cookie)).status).toBe(302);
  }
});

test("unknown and revoked sessions redirect before rendering, and a failed check does not sign out", async () => {
  const unknown = `${SESSION_COOKIE}=${newToken()}`;
  expect((await get("/", unknown)).status).toBe(302);
  expect((await get("/water.data", unknown)).headers["x-remix-redirect"]).toBe("/auth/login?returnTo=%2Fwater");
  const active = `${SESSION_COOKIE}=${api.session("viewer")}`;
  expect((await get("/", active)).status).toBe(200);
  api.sessions.clear();
  expect((await request(bff.app).head("/").set("Host", HOST).set("Cookie", active)).status).toBe(302);
  api.drop = 2;
  const unavailable = await get("/", active);
  expect(unavailable.status).toBe(503);
  expect(unavailable.headers["set-cookie"]).toBeUndefined();
});

test("/healthz, /readyz, /auth/*, hashed assets, fonts and the route manifest skip the check", async () => {
  expect((await get("/healthz")).status).toBe(200);
  expect((await get("/readyz")).status).toBe(200);
  // Sign-in itself is never sent back to sign-in; here Authentik is down, so it answers 503.
  expect((await get("/auth/login")).status).toBe(503);
  for (const path of ["/assets/entry.client-x1.js", "/fonts/ibm-plex-sans-latin-wght-normal.woff2", "/__manifest?paths=%2Fwater&version=abc"]) {
    const response = await get(path);
    expect(response.status, path).toBe(404);
    expect(response.headers.location, path).toBeUndefined();
  }
});

test("a sign-in that /auth/* refused goes through the gate to the page renderer, never back to sign-in", async () => {
  // Authentik is down here: sign-in gets SCR-09's unavailable card, and a callback without its login cookie the failed one.
  const login = await get("/auth/login?returnTo=%2Fwater");
  expect([login.status, login.headers.location]).toEqual([503, undefined]);
  expect(login.text).toContain("<h1>Sign-in is unavailable</h1>");
  const callback = await get("/auth/callback?code=synthetic&state=synthetic");
  expect([callback.status, callback.headers.location]).toEqual([400, undefined]);
  expect(callback.text).toContain("<h1>Sign-in didn't complete</h1>");
  expect(bff.lines.map((line) => [line.route, line.status])).toEqual([["/auth/login", 503], ["/auth/callback", 400]]);
});

test("React Router's single-fetch data request gets the redirect as 204 X-Remix-Redirect with a document reload", async () => {
  const data = await get("/water.data?_routes=root%2Croutes%2Fwater&line=L01");
  expect(data.status).toBe(204);
  expect(data.headers).toMatchObject({
    "x-remix-redirect": `/auth/login?returnTo=${encodeURIComponent("/water?line=L01")}`,
    "x-remix-status": "302",
    "x-remix-reload-document": "true",
  });
  expect(data.headers.location).toBeUndefined();
  expect((await get("/_.data")).headers["x-remix-redirect"]).toBe("/auth/login?returnTo=%2F");
  expect((await get("/water/_.data?_routes=root")).headers["x-remix-redirect"]).toBe("/auth/login?returnTo=%2Fwater%2F");
  // With a session the data request reaches React Router.
  expect((await get("/water.data", `${SESSION_COOKIE}=${api.session()}`)).status).toBe(404);
});

test("readCookie takes the named cookie only; shortHash is the first 12 hex characters of SHA-256", () => {
  const headers = { cookie: `x${SESSION_COOKIE}=a; ${SESSION_COOKIE}_old=b;  ${SESSION_COOKIE} = c ; ${SESSION_COOKIE}=d` };
  expect(readCookie(/** @type {any} */ ({ headers }), SESSION_COOKIE)).toBe("c");
  expect(readCookie(/** @type {any} */ ({ headers: {} }), SESSION_COOKIE)).toBeUndefined();
  // printf jason | shasum -a 256 | cut -c1-12
  expect(shortHash("jason")).toBe("06b9a6eacd7a");
  expect(shortHash("Jason")).not.toBe("06b9a6eacd7a");
});

test("the synthetic-monitoring bearer loads the landing page only; it is off when unset (#1924)", async () => {
  const monitor = randomBytes(48).toString("base64url");
  const closed = await closedOrigin();
  const watched = startBff({ ...bffEnv({ issuer: `${closed}/application/o/verdify-dashboard/`, api: closed }), SYNTHETIC_MONITOR_TOKEN: monitor });
  try {
    const as = (/** @type {string} */ path, /** @type {string} */ authorization, method = "get") => request(watched.app)[method](path).set("Host", HOST).set("Authorization", authorization);
    const home = await as("/", `Bearer ${monitor}`);
    expect(home.status).toBe(200);
    expect(home.text).toContain("<h1>Now</h1>");
    expect((await as("/", `Bearer ${monitor}`, "head")).status).toBe(200);
    expect(watched.lines[0]).toMatchObject({ route: "/", status: 200, actor: "synthetic-monitor" });
    // Nothing else: other pages and their data requests go to sign-in, and /api has no session to forward.
    for (const path of ["/water", "/settings", "/_.data"]) expect((await as(path, `Bearer ${monitor}`)).status, path).not.toBe(200);
    expect((await as("/api/v1/now", `Bearer ${monitor}`)).status).toBe(401);
    // A wrong, truncated, extended or differently-schemed credential is anonymous.
    for (const header of [`Bearer ${monitor.slice(1)}`, `Bearer ${monitor}x`, `bearer ${monitor}`, `Basic ${monitor}`, `Bearer  ${monitor}`, "Bearer "]) {
      const refused = await as("/", header);
      expect([refused.status, refused.headers.location], header).toEqual([302, "/auth/login?returnTo=%2F"]);
    }
    expect(JSON.stringify(watched.lines)).not.toContain(monitor);
  } finally {
    watched.app.locals.close();
  }
  // Unset (the default): the same header is anonymous.
  const unset = await request(bff.app).get("/").set("Host", HOST).set("Authorization", `Bearer ${monitor}`);
  expect([unset.status, unset.headers.location]).toEqual([302, "/auth/login?returnTo=%2F"]);
});

test("with the operator API away a page explains it at the same URL with 503; .data, /api and /readyz keep their answers", async () => {
  const cookie = `${SESSION_COOKIE}=${api.session()}`;
  const card = SIGN_IN_REFUSALS.api_unavailable;
  const closed = await closedOrigin();
  const away = startBff(bffEnv({ issuer: `${closed}/application/o/verdify-dashboard/`, api: closed }));
  const load = (/** @type {string} */ path) => request(away.app).get(path).set("Host", HOST).set("Cookie", cookie);
  try {
    for (const path of ["/", "/water?line=L01"]) {
      const response = await load(path);
      expect(response.status, path).toBe(503);
      expect(response.headers["content-type"], path).toMatch(/^text\/html/);
      expect(response.headers.location, path).toBeUndefined();
      expect(response.headers["set-cookie"], path).toBeUndefined();
      expect(response.text, path).toContain(`<h1>${card.title}</h1>`);
      expect(response.text, path).toContain(`Request id ${away.lines.at(-1)?.request_id}`);
      expect(response.text, path).not.toMatch(/127\.0\.0\.1|ECONNREFUSED/);
    }
    const data = await load("/water.data");
    expect([data.status, data.text]).toEqual([503, "Service Unavailable"]);
    const read = await load("/api/v1/now");
    expect([read.status, read.body.code]).toEqual([503, "unavailable"]);
    expect((await request(away.app).get("/readyz")).body).toMatchObject({ status: "ready" });
    // Without a session there is nothing to check: sign-in as before.
    expect((await request(away.app).get("/water").set("Host", HOST)).headers.location).toBe("/auth/login?returnTo=%2Fwater");
  } finally {
    away.app.locals.close();
  }
});

test("an API that answers with an error, or holds eight checks, gives the same page; the ninth says when to retry", async () => {
  const cookie = `${SESSION_COOKIE}=${api.session()}`;
  const title = `<h1>${SIGN_IN_REFUSALS.api_unavailable.title}</h1>`;
  // The client retries a dropped read once.
  api.drop = 2;
  expect((await get("/", cookie)).text).toContain(title);
  api.hold = true;
  const slow = startBff(bffEnv({ issuer: `${await closedOrigin()}/application/o/verdify-dashboard/`, api: api.url }), { upstreamTimeoutMs: 1000 });
  const server = slow.app.listen(0, "127.0.0.1");
  try {
    const seen = api.requests.length;
    const load = () => request(server).get("/").set("Host", HOST).set("Cookie", cookie);
    const held = Array.from({ length: 8 }, () => load().then((response) => response));
    while (api.requests.length < seen + 8) await new Promise((resolve) => { setTimeout(resolve, 5); });
    const ninth = await load();
    expect([ninth.status, ninth.headers["retry-after"]]).toEqual([503, "5"]);
    expect(ninth.text).toContain(title);
    for (const response of await Promise.all(held)) {
      expect(response.status).toBe(503);
      expect(response.headers["retry-after"]).toBeUndefined();
    }
  } finally {
    slow.app.locals.close();
    server.closeAllConnections();
    server.close();
  }
});
