// SPDX-License-Identifier: MIT
import { useQuery } from "@tanstack/react-query";
import { useId } from "react";
import type { Now } from "../lib/operator-api";
import { OperatorOnly } from "../lib/session";
import { NOW_QUERY_KEY } from "../lib/shell";
import { useStop } from "../lib/writes";
import { Button } from "./button";
import { cls } from "./common";

/** A Stop the caller already holds: Now's route keeps `useStop` so its reads speed up while the Stop confirms. */
export type StopAllControl = { stop: () => void; sending: boolean };

/** What a Stop does to a fertilizer run: the controller flushes the line with clean water after it (at most 1,800 s). */
export const FLUSH_NOTE = "Stop ends the feed. Then clean water flushes the line for up to 30 min; press Stop again to end the flush.";
/** A fertilizer run in its prewet or feed: a Stop now is followed by the flush. In the flush itself a Stop ends it. */
const feeding = (now: Pick<Now, "running"> | undefined) => now?.running.some((entry) => entry.cause === "feed" || entry.cause === "prewet") ?? false;

/**
 * Stop all water (redesign §2.5), the one component every place that offers it uses: API-IRR-07 `{}` through
 * `useStop`, operators only, one tap, no dialog, one Idempotency-Key per tap, "Sending…" until the 202 and then the
 * Stop result toast. Filled red, and never disabled by the writes flag. It lives in exactly three places: Now's quick
 * actions, the Water header (all three tabs) and a fence-breach alert. `compact` reads "■ Stop all" at 860 px and
 * below, where it shares Water's sticky tab row; `wide` is full width on phones. The ■ is drawn (`.glyph-stop`): the
 * self-hosted IBM Plex has no geometric shapes, so a character would fall back to another font. While fertilizer is fed,
 * `FLUSH_NOTE` stands beside it: it reads the shell's API-02 entry and never asks for one itself.
 */
export function StopAllWater({ compact = false, wide = false, control }: { compact?: boolean; wide?: boolean; control?: StopAllControl }) {
  const own = useStop();
  const sending = control ? control.sending : own.sending;
  const stop = control ? control.stop : () => { void own.stop(); };
  const now = useQuery<Now>({ queryKey: NOW_QUERY_KEY, enabled: false }).data;
  const noteId = useId();
  const note = feeding(now);
  return <><Button variant="stop" write wide={wide} busy={sending} aria-describedby={note ? noteId : undefined} className={cls("stop-all-water", compact && "stop-all-water-compact")} onClick={stop}>
    {/* One flex item for the words, so the button's gap never doubles the space before "water", which compact hides. */}
    <span className="glyph glyph-stop" aria-hidden="true" /><span>Stop all <span className="stop-all-water-word">water</span></span>
  </Button>
  {note && <OperatorOnly><span id={noteId} className="stop-all-note">{FLUSH_NOTE}</span></OperatorOnly>}</>;
}
