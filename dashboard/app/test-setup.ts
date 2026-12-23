// SPDX-License-Identifier: MIT
// Before each test file that shares its worker with others (vitest.config.ts): it starts as in a worker of its own, with
// the app's modules loaded anew, real timers, the original globals and a clean page. Installed packages stay loaded.
import { vi } from "vitest";

vi.useRealTimers();
vi.unstubAllGlobals();
vi.unstubAllEnvs();
vi.resetModules();
if (typeof document !== "undefined") {
  const { cleanup } = await import("@testing-library/react");
  cleanup();
  document.head.replaceChildren();
  document.body.replaceChildren();
  for (const node of [document.documentElement, document.body]) for (const name of node.getAttributeNames()) node.removeAttribute(name);
  // What tests set on objects that stay: the first file's setup finds the originals.
  Reflect.deleteProperty(document, "visibilityState");
  const worker = globalThis as unknown as Record<symbol, Pick<typeof URL, "createObjectURL" | "revokeObjectURL"> | undefined>;
  Object.assign(URL, (worker[Symbol.for("test-setup.URL")] ??= { createObjectURL: URL.createObjectURL, revokeObjectURL: URL.revokeObjectURL }));
}
