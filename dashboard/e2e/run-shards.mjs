// SPDX-License-Identifier: MIT
/**
 * The browser suite as shards at once, the last part of `pnpm test:browser` (after the guard, the settings fixture and
 * the one build): `playwright test --shard=i/N` for each shard, each with its own fixture API, BFF and ingress
 * PW_PORT_OFFSET ports apart (`e2e/ports.mjs`), because one fixture API holds one state, and its own artifacts
 * (PW_SHARD). One worker each, three at once, fits the dashboard step: about a third of the suite's twenty-odd minutes on
 * one worker, on the step's 6 CPUs after vitest's 13 minutes. Every line a shard prints carries `[i/N]`, and the run
 * fails when any shard fails or dies. Arguments after the script go to every shard (`-- --grep @webkit`).
 *
 * PW_SHARD_GROUP=g/G splits the suite across G CI jobs (#1984): the suite becomes SHARDS × G shards and this job runs
 * its SHARDS of them, (g-1)·SHARDS+1 to g·SHARDS, on the same ports as an ungrouped run. Unset runs all SHARDS here.
 */
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { createInterface } from "node:readline";
import { SHARD_PORT_STEP } from "./ports.mjs";

export const SHARDS = 3;

/**
 * Shard `index` (from 1) of the run: its environment and its arguments for Playwright's CLI.
 * @param {number} index
 * @param {number} total
 * @param {readonly string[]} args
 * @param {Record<string, string | undefined>} env
 */
export function shardJob(index, total, args, env, slot = index) {
  return {
    args: ["test", `--shard=${index}/${total}`, ...args],
    env: { ...env, PW_SHARD: String(index), PW_PORT_OFFSET: String((slot - 1) * SHARD_PORT_STEP) },
  };
}

/**
 * This job's part of the suite from PW_SHARD_GROUP (`g/G`, 1 ≤ g ≤ G ≤ 10): the total shard count and the first shard
 * index it runs. Unset or empty is the whole suite here.
 * @param {string | undefined} raw
 * @param {number} [perJob]
 * @returns {{ total: number, first: number }}
 */
export function shardGroup(raw, perJob = SHARDS) {
  if (raw === undefined || raw === "") return { total: perJob, first: 1 };
  const match = /^(\d{1,2})\/(\d{1,2})$/.exec(raw);
  const [group, groups] = match ? [Number(match[1]), Number(match[2])] : [0, 0];
  if (!(groups >= 1 && groups <= 10 && group >= 1 && group <= groups)) {
    throw new Error(`PW_SHARD_GROUP must be g/G with 1 <= g <= G <= 10, not ${JSON.stringify(raw)}`);
  }
  return { total: perJob * groups, first: (group - 1) * perJob + 1 };
}

/**
 * Runs the shards at once and resolves with each one's exit: its code, or 1 when a signal or a failed start ended it.
 * `first` and `count` select which of the `total` shards run here (all by default).
 * @param {{ cli: string, total?: number, first?: number, count?: number, args?: readonly string[], env?: Record<string, string | undefined>, out?: NodeJS.WritableStream, err?: NodeJS.WritableStream }} options
 * @returns {Promise<{ index: number, code: number }[]>}
 */
export async function runShards({ cli, total = SHARDS, first = 1, count = total - first + 1, args = [], env = process.env, out = process.stdout, err = process.stderr }) {
  const children = [];
  const stop = (signal) => { for (const child of children) child.kill(signal); };
  process.once("SIGTERM", stop).once("SIGINT", stop);
  try {
    return await Promise.all(Array.from({ length: count }, (_, offset) => new Promise((resolve) => {
      const index = first + offset;
      const job = shardJob(index, total, args, env, offset + 1);
      const child = spawn(process.execPath, [cli, ...job.args], { env: job.env, stdio: ["ignore", "pipe", "pipe"] });
      children.push(child);
      const prefix = `[${index}/${total}] `;
      const lines = [[child.stdout, out], [child.stderr, err]].map(([input, sink]) => new Promise((done) => {
        createInterface({ input, crlfDelay: Infinity }).on("line", (line) => sink.write(`${prefix}${line}\n`)).on("close", done);
      }));
      let started = true;
      child.on("error", (error) => {
        started = false;
        err.write(`${prefix}could not start: ${error.message}\n`);
        resolve({ index, code: 1 });
      });
      child.on("close", (code, signal) => {
        void Promise.all(lines).then(() => resolve({ index, code: started && signal === null && code !== null ? code : 1 }));
      });
    })));
  } finally {
    process.off("SIGTERM", stop).off("SIGINT", stop);
  }
}

if (import.meta.main) {
  const cli = createRequire(import.meta.url).resolve("@playwright/test/cli");
  const { total, first } = shardGroup(process.env.PW_SHARD_GROUP);
  const results = await runShards({ cli, total, first, count: SHARDS, args: process.argv.slice(2) });
  const failed = results.filter((result) => result.code !== 0);
  process.stdout.write(`browser shards: ${results.length - failed.length} of ${results.length} passed (${first} to ${first + results.length - 1} of ${total})${failed.length ? `; failed: ${failed.map((result) => `${result.index}/${total} (exit ${result.code})`).join(", ")}` : ""}\n`);
  process.exitCode = failed.length ? 1 : 0;
}
