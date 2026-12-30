// SPDX-License-Identifier: MIT
/**
 * The browser session as the BFF sees it (architecture §4): an opaque __Host- cookie it checks for shape, sets,
 * clears and forwards, but never resolves. The operator API resolves the token on every /v1 call, and its 401 shows
 * the session-ended card (#1124).
 */
import { createHash, timingSafeEqual } from "node:crypto";
import { URLSearchParams } from "node:url";

export const SESSION_COOKIE = "__Host-verdify_session";
/** 4 h, the dashboard_session lifetime INT-01 grants. */
export const SESSION_MAX_AGE_S = 14_400;
/** Every BFF cookie is __Host-: HttpOnly, Secure, SameSite=Lax, Path=/ and no Domain. */
export const COOKIE_ATTRIBUTES = Object.freeze({ httpOnly: true, secure: true, sameSite: "lax", path: "/" });
// SessionToken.token: 32 random bytes in base64url.
const TOKEN = /^[A-Za-z0-9_-]{43}$/;
// The longest page URL carried as returnTo; a longer one returns to "/" (BFF-01 keeps at most 2,048 characters).
const MAX_RETURN_TO = 2048;
// The longest request target server.mjs serves (414 past it), which the sign-in redirect must stay within.
const MAX_TARGET = 4096;

/**
 * The first cookie named `name` in the Cookie header, as sent; undefined when there is none.
 * @param {import("express").Request} req
 * @param {string} name
 * @returns {string | undefined}
 */
export function readCookie(req, name) {
  const header = req.headers.cookie;
  if (typeof header !== "string") return undefined;
  for (const pair of header.split(";")) {
    const equals = pair.indexOf("=");
    if (equals !== -1 && pair.slice(0, equals).trim() === name) return pair.slice(equals + 1).trim();
  }
  return undefined;
}

/** @param {unknown} value */
export function isSessionToken(value) {
  return typeof value === "string" && TOKEN.test(value);
}

/**
 * The session cookie when it is well-formed (43 base64url characters), else null.
 * @param {import("express").Request} req
 */
export function sessionToken(req) {
  const value = readCookie(req, SESSION_COOKIE);
  return isSessionToken(value) ? value : null;
}

/**
 * How a log line names a user or a session: the first 12 hex characters of the value's SHA-256.
 * @param {string} value
 */
export function shortHash(value) {
  return createHash("sha256").update(value, "utf8").digest("hex").slice(0, 12);
}

/** @param {import("express").Response} res @param {string} token */
export function setSessionCookie(res, token) {
  res.cookie(SESSION_COOKIE, token, { ...COOKIE_ATTRIBUTES, maxAge: SESSION_MAX_AGE_S * 1000 });
}

/** @param {import("express").Response} res */
export function clearSessionCookie(res) {
  res.clearCookie(SESSION_COOKIE, COOKIE_ATTRIBUTES);
}

/**
 * Sign-in for a page: /auth/login with the page's path and query as returnTo, or "/" when the page is longer than
 * BFF-01 keeps or its encoded form would make /auth/login itself too long to serve.
 * @param {string} pathAndQuery
 */
export function loginLocation(pathAndQuery) {
  const location = `/auth/login?returnTo=${encodeURIComponent(pathAndQuery)}`;
  return pathAndQuery.length <= MAX_RETURN_TO && location.length <= MAX_TARGET ? location : "/auth/login?returnTo=%2F";
}

/**
 * The page a React Router single-fetch request loads data for: /x.data is /x, and /x/_.data is /x/ (so /_.data is
 * /). Its own _routes parameter is dropped.
 * @param {string} path
 * @param {string} query without the leading "?"
 */
function pageOfDataRequest(path, query) {
  const page = path.endsWith("/_.data") ? path.slice(0, -"_.data".length) : path.slice(0, -".data".length) || "/";
  const params = new URLSearchParams(query);
  params.delete("_routes");
  const search = params.toString();
  return search ? `${page}?${search}` : page;
}

/** The one page the synthetic-monitoring bearer may load: the signed-in landing page, Now (#1924). */
export const MONITOR_PAGE = "/";

/**
 * Whether the request carries `Authorization: Bearer <token>` with the synthetic-monitoring token. Both sides are
 * hashed first, so the comparison takes the same time whatever the length or content of the presented value.
 * @param {import("express").Request} req
 * @param {string | null | undefined} token
 */
export function presentsMonitorToken(req, token) {
  if (!token) return false;
  const header = req.headers.authorization;
  if (typeof header !== "string") return false;
  const match = /^Bearer ([\x21-\x7e]+)$/.exec(header);
  if (!match) return false;
  const digest = (/** @type {string} */ value) => createHash("sha256").update(value, "utf8").digest();
  return timingSafeEqual(digest(match[1]), digest(token));
}

/**
 * The operator API could not confirm the session: a page request goes on to React Router, which renders SCR-09's
 * api_unavailable card at the same URL with status 503 (app/lib/page-context.ts), as it does for a refused sign-in. A
 * single-fetch data request keeps its plain 503, which the page's error boundary handles. Neither says what failed.
 * @param {import("express").Request} req
 * @param {import("express").Response} res
 * @param {import("express").NextFunction} next
 */
function operatorUnavailable(req, res, next) {
  // The visitor left during the lookup: rendering would strand a render slot.
  if (res.destroyed) return;
  if (req.path.endsWith(".data")) return void res.sendStatus(503);
  res.locals.authError = { reason: "api_unavailable", requestId: res.locals.requestId };
  next();
}

/**
 * Pages need a session confirmed by the operator API; /healthz, /readyz, /auth/* and /api/* are routed before this. A GET or
 * HEAD without one answers 302 to sign-in, so anonymous GET / goes to /auth/login?returnTo=%2F. React Router's
 * single-fetch data request (*.data) gets the same redirect in its own form (204 with X-Remix-Redirect and
 * X-Remix-Reload-Document), because a hydrated client's fetch would follow a 302 to Authentik and fail
 * cross-origin. Hashed assets, fonts and the lazy route manifest skip the check: the manifest carries only route ids
 * and module paths, which the public assets already hold. So does a sign-in that /auth/* refused (it carries
 * res.locals.authError): React Router renders its SCR-09 card at the same URL (#1124), where a redirect to sign-in
 * would loop. With the operator API away the page explains it (operatorUnavailable). The synthetic-monitoring bearer (#1924; SYNTHETIC_MONITOR_TOKEN, absent by default) passes for a GET or
 * HEAD of MONITOR_PAGE only: it is no session, so every other page still redirects it to sign-in and every /api call
 * (routed before this gate) still answers 401 to it.
 * @param {{ operator: ReturnType<typeof import("./proxy.mjs").createOperatorClient>, monitorToken?: string | null }} options
 * @returns {import("express").RequestHandler}
 */
export function pageGate({ operator, monitorToken = null }) {
  // Bound outstanding checks separately from the four render slots.
  let checking = 0;
  return async (req, res, next) => {
    if (res.locals.authError) return next();
    if (req.method !== "GET" && req.method !== "HEAD") return void res.sendStatus(405);
    // Static files have already been served. A miss must not fall through to a page render.
    if (req.path.startsWith("/assets/") || req.path.startsWith("/fonts/")) return void res.sendStatus(404);
    if (req.path === "/__manifest") return next();
    if (req.path === MONITOR_PAGE && presentsMonitorToken(req, monitorToken)) {
      res.locals.logFields.actor = "synthetic-monitor";
      return next();
    }
    const session = sessionToken(req);
    if (session) {
      if (checking >= 8) {
        res.set("Retry-After", "5");
        return operatorUnavailable(req, res, next);
      }
      checking += 1;
      let status;
      try {
        const response = await operator.forward("/v1/me", {
          method: "GET",
          headers: { "x-dashboard-session": session, "x-request-id": res.locals.requestId },
        });
        response.resume();
        status = response.statusCode;
      } catch {
        return operatorUnavailable(req, res, next);
      } finally {
        checking -= 1;
      }
      // A close during the lookup would otherwise strand a render slot.
      if (res.destroyed) return;
      if (status === 200) return next();
      if (status !== 401) return operatorUnavailable(req, res, next);
    }
    if (req.path.endsWith(".data")) {
      const mark = req.originalUrl.indexOf("?");
      const location = loginLocation(pageOfDataRequest(req.path, mark === -1 ? "" : req.originalUrl.slice(mark + 1)));
      res.set({ "X-Remix-Redirect": location, "X-Remix-Status": "302", "X-Remix-Reload-Document": "true" });
      res.status(204).end();
      return;
    }
    res.location(loginLocation(req.originalUrl)).status(302).end();
  };
}
