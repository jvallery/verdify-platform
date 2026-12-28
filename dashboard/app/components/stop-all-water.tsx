// SPDX-License-Identifier: MIT
import { notifyManager, useQueryClient } from "@tanstack/react-query";
import { useCallback, useId, useSyncExternalStore } from "react";
import type { IrrigationStatus, Now } from "../lib/operator-api";
import { readKey } from "../lib/queries";
import { OperatorOnly } from "../lib/session";
import { NOW_QUERY_KEY } from "../lib/shell";
import { useStop } from "../lib/writes";
import { Button } from "./button";
import { cls } from "./common";

/** A Stop the caller already holds: Now's route keeps `useStop` so its reads speed up while the Stop confirms. */
export type StopAllControl = { stop: () => void; sending: boolean };

/** What a Stop does to a fertilizer run: a flush the run has (at most 1,800 s of clean water) still follows it. */
export const FLUSH_NOTE = "Stop ends the feed. If the run has a flush, clean water follows for up to 30 min; press Stop again to end it.";
const feeds = (entry: { readonly cause?: string | null }) => entry.cause === "feed" || entry.cause === "prewet";

/**
 * True in the prewet or feed of a fertilizer run. API-02 knows only the valves that are open; API-IRR-01, where a screen
 * polls it, has the controller's run, also between two mist pulses. API-IRR-01 does not count when it is a minute older
 * than API-02 (the screen that polled it is gone) or when a newer API-02 shows the flush. Both are read from the cache
 * without an observer: one here, on every page, would keep an old API-IRR-01 answer alive, and Stop's result reads it.
 */
function useFeeding(): boolean {
  const client = useQueryClient();
  const subscribe = useCallback((changed: () => void) => client.getQueryCache().subscribe(notifyManager.batchCalls(changed)), [client]);
  return useSyncExternalStore(subscribe, () => {
    const now = client.getQueryState<Now>(NOW_QUERY_KEY);
    const water = client.getQueryState<IrrigationStatus>(readKey("API-IRR-01"));
    if (now?.data?.running.some(feeds)) return true;
    const age = (now?.dataUpdatedAt ?? 0) - (water?.dataUpdatedAt ?? 0);
    if (age >= 60_000 || (age > 0 && now?.data?.running.some((entry) => entry.cause === "flush"))) return false;
    return water?.data?.active_runs.some(feeds) ?? false;
  }, () => false);
}

/**
 * Stop all water (redesign §2.5), the one component every place that offers it uses: API-IRR-07 `{}` through
 * `useStop`, operators only, one tap, no dialog, one Idempotency-Key per tap, "Sending…" until the 202 and then the
 * Stop result toast. Filled red, and never disabled by the writes flag. It lives in exactly three places: Now's quick
 * actions, the Water header (all three tabs) and a fence-breach alert. `compact` reads "■ Stop all" at 860 px and
 * below, where it shares Water's sticky tab row; `wide` is full width on phones. The ■ is drawn (`.glyph-stop`): the
 * self-hosted IBM Plex has no geometric shapes, so a character would fall back to another font. While fertilizer is fed,
 * `FLUSH_NOTE` stands beside it, in the flow, so it covers nothing.
 */
export function StopAllWater({ compact = false, wide = false, control }: { compact?: boolean; wide?: boolean; control?: StopAllControl }) {
  const own = useStop();
  const sending = control ? control.sending : own.sending;
  const stop = control ? control.stop : () => { void own.stop(); };
  const noteId = useId();
  const note = useFeeding();
  return <><Button variant="stop" write wide={wide} busy={sending} aria-describedby={note ? noteId : undefined} className={cls("stop-all-water", compact && "stop-all-water-compact")} onClick={stop}>
    {/* One flex item for the words, so the button's gap never doubles the space before "water", which compact hides. */}
    <span className="glyph glyph-stop" aria-hidden="true" /><span>Stop all <span className="stop-all-water-word">water</span></span>
  </Button>
  {note && <OperatorOnly><span id={noteId} className="stop-all-note">{FLUSH_NOTE}</span></OperatorOnly>}</>;
}
