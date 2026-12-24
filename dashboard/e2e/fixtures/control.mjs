// SPDX-License-Identifier: MIT
import { lawOf } from "./law.mjs";
/**
 * WP4's named fixtures (Control, redesign §10.6). Each is a patch over the base `in-band` world, written with world.mjs's
 * exported helpers (`clock`, `lineOf`, `itemOf`, `settingOf`, `runLine`, `openAlert`, …) the way the fixtures in
 * world.mjs are, and it may apply a base fixture first (`import { FIXTURES as BASE } from "./world.mjs"`, then
 * `BASE["l01-running"](world)`). index.mjs registers this map
 * once, through `registerFixtures`; a name already registered (a base fixture's or another package's) fails the import,
 * so no package shadows another. Screen packages add fixtures here only, never in world.mjs or operations.mjs.
 *
 * @type {Readonly<Record<string, (world: any) => void>>}
 */
export const FIXTURES = {
  // System → Controller with memory running short: the last minute's low is under its 25 kB warning line and the
  // largest free block under its 16 kB line, so the verdict and the meters say so, in words.
  "controller-heap-low": (world) => {
    world.controller = { ...world.controller, heap_free_kb: 28.4, heap_largest_block_kb: 9.6 };
    // API-35's lows over the same minutes (law.mjs builds the base on first use).
    lawOf(world);
    Object.assign(world.system.health, { min_free_kb: 21.3, minute_low_kb: 24.1, largest_block_minute_low_kb: 8.8, loop_worst_ms: 61.2, restart_count: 4 });
  },
};
