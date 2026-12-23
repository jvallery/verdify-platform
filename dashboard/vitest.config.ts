// SPDX-License-Identifier: MIT
import { globSync, readFileSync } from "node:fs";
import { availableParallelism } from "node:os";
import { configDefaults, defineConfig } from "vitest/config";
// One worker per spare CPU, at most four: the in-cluster step's pod runs the files side by side, and a laptop keeps a
// CPU free (`--maxWorkers` on the command line overrides it). The longest test (Water's line controls, 11 minutes of
// fake time polled every 5 s) takes about 16 s there and several times that on a busy node, so a test gets 120 s.
const maxWorkers = Math.min(4, Math.max(1, availableParallelism() - 1));
const limits = { testTimeout: 120_000, hookTimeout: 60_000 };
// The files share these workers: one for each file, which loads jsdom, React and the router anew, took nearly half of
// the run's processor time. app/test-setup.ts gives every file fresh app modules and a clean page. A file that changes
// more than that puts back (it mocks a module other than uPlot, or patches a prototype) keeps a worker of its own. When
// a test fails only beside others, `vitest run --isolate` gives every file its own.
const include = ["app/**/*.test.{ts,tsx}", "bff/**/*.test.mjs"];
const CHANGES_MORE = /\bvi\.(mock\((?!"uplot",)|doMock|hoisted|resetModules)|\.prototype\b/;
const own = globSync(include, { cwd: import.meta.dirname }).filter((file) => CHANGES_MORE.test(readFileSync(`${import.meta.dirname}/${file}`, "utf8")));
const shared = { ...limits, isolate: false, setupFiles: ["./app/test-setup.ts"], exclude: [...configDefaults.exclude, ...own] };
export default defineConfig({
  test: {
    maxWorkers,
    // A worker goes on only to files of its own project. The projects run in the order of their names, large files first.
    projects: [
      { test: { name: "logic", include: ["app/**/*.test.ts", "bff/**/*.test.mjs"], ...shared } },
      { test: { name: "own worker", include: own, ...limits } },
      { test: { name: "pages", include: ["app/**/*.test.tsx"], ...shared } },
    ],
  },
});
