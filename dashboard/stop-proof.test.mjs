// SPDX-License-Identifier: MIT
// `node --test dashboard/stop-proof.test.mjs`, with nothing installed: useStop (app/lib/writes.ts) as the page runs it,
// against a controller that keeps the live cadence, one climate row every 60 s and each relay's OFF within seconds.
// React, the toasts and the API client are stubs, so the file also runs on a version from before a change to it.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { mock, test } from "node:test";

const START = Date.parse("2026-11-02T17:42:00Z");
const LINES = ["drip_wall", "drip_wall_fert", "fert_master_valve", "mister_center", "drip_center", "drip_center_fert", "mister_south", "mister_south_fert", "mister_west", "mister_west_fert", "fog"]
  .map((equipment, index) => ({ id: `L${String(index + 1).padStart(2, "0")}`, name: equipment, equipment }));
const COMMAND = "00000000-0000-4000-8000-000000000015";
const iso = (ms) => new Date(ms).toISOString();

let api;
let toast;
class ApiError extends Error {}
class SessionEnded extends Error {}
/** What writes.ts imports, by name; a name it may import and this test never reaches is a function that does nothing. */
const STUBS = {
  createElement: () => null, Fragment: "fragment", useCallback: (fn) => fn, useEffect: () => {}, useRef: (current) => ({ current }), useState: (value) => [value, () => {}],
  useQueryClient: () => ({ getQueryState: () => undefined, getQueryData: () => undefined, setQueryData: () => {}, cancelQueries: async () => {} }), hashKey: JSON.stringify,
  useToast: () => ({ show: (options) => { toast = options; } }), CLIMATE_REPORTING_S: 300, HEARTBEAT_FRESH_S: 180, LINES, lineDisplayName: (id) => id, nameLineCodes: (text) => text,
  ApiError, SessionEnded, newIdempotencyKey: () => "key", apiWrite: async () => ({ data: { command_id: COMMAND }, replayed: false }),
  apiGet: async (operation) => (operation === "API-02" ? api.now() : api.command()), engineFlag: () => true, readKey: (id) => [id], SETTLING_INTERVAL_MS: 5000, POLL_TIMEOUT_MS: 10_000, NOW_QUERY_KEY: ["now"],
};
async function loadUseStop() {
  const source = stripTypeScriptTypes(readFileSync(new URL("./app/lib/writes.ts", import.meta.url), "utf8"));
  const names = [];
  const body = source.replace(/^import\s*\{([^}]*)\}\s*from\s*"[^"]+";/gm, (_all, list) => {
    for (const name of list.split(",").map((item) => item.trim()).filter(Boolean)) names.push(name.split(/\s+as\s+/).pop());
    return "";
  });
  globalThis.stopProofStubs = Object.fromEntries(names.map((name) => [name, STUBS[name] ?? (() => null)]));
  const module = await import(`data:text/javascript,${encodeURIComponent(`const { ${names.join(", ")} } = globalThis.stopProofStubs;\n${body}`)}`);
  return module.useStop;
}

/** The API after a Stop at `pressed`: receipt after 3 s, L01's OFF `offAfter` ms after the press, climate rows at :40. */
function controller({ pressed, offAfter = 3000, climateAt = null, missing = null }) {
  const delivered = pressed + 3000;
  const off = () => Date.now() >= pressed + offAfter;
  return {
    command: () => ({
      command_id: COMMAND, kind: "stop", line_id: null, status: Date.now() >= delivered ? "sent" : "pending", delivered_at: Date.now() >= delivered ? iso(delivered) : null,
      stop_readings: Date.now() < delivered ? null : LINES.map(({ id, equipment }) => ({ equipment, line_id: id, observed_at: null, state: equipment === missing || (id === "L01" && !off()) ? "unknown" : "off" })),
    }),
    now: () => {
      const age = (Math.floor(Date.now() / 1000) + 20) % 60;
      const observed = climateAt ?? Date.now() - age * 1000;
      const fresh = { observed_at: iso(observed), age_s: age, cadence_s: 60, stale: false };
      return { server_time: iso(Date.now()), running: [], overrides: [], freshness: { climate: fresh, ingestor: fresh } };
    },
  };
}
async function pressStop(phase, options = {}) {
  const useStop = await loadUseStop();
  mock.timers.enable({ apis: ["setTimeout", "Date"], now: START + phase });
  try {
    toast = null;
    api = controller({ pressed: Date.now(), ...options });
    await useStop().stop();
    for (let second = 0; second < 20 && toast === null; second += 1) {
      mock.timers.tick(1000);
      for (let turn = 0; turn < 50; turn += 1) await Promise.resolve();
    }
    return toast?.kind ?? "nothing";
  } finally {
    mock.timers.reset();
  }
}

test("a Stop that worked reads stopped within 20 s at every second of the climate minute", async () => {
  const results = [];
  for (let second = 0; second < 60; second += 1) results.push(await pressStop(second * 1000));
  assert.equal(results.filter((kind) => kind === "success").length, 60);
});
test("a valve whose state is unknown is never confirmed, whatever the climate row says", async () => {
  assert.equal(await pressStop(0, { missing: "mister_south", climateAt: START + 3001 }), "failure");
});
test("an equipment write that comes after the 20 s is never confirmed", async () => {
  assert.equal(await pressStop(0, { offAfter: 25_000, climateAt: START + 3001 }), "failure");
});
