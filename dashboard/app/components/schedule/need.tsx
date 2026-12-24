// SPDX-License-Identifier: MIT
import { ApiError, type WateringNeed } from "../../lib/operator-api";
import { formatNumber, formatValue, shortDateTime } from "../../lib/format";
import { READ_INTERVAL_MS, useApiRead } from "../../lib/queries";
import { Details } from "../details";
import { PanelError } from "../panel";
import { Table, type TableColumn } from "../table";
import { zoneLabel } from "../water/soil-model";

type Reading = WateringNeed["runs"][number]["readings"][number];
type Row = Reading & { key: string; started_at: string; gal: number };
const probeName = (probe: string) => zoneLabel(probe.replace("soil_moisture_", ""));
const NOT_MEASURED = "Not measured";
const VERDICTS: Readonly<Record<string, string>> = { measured: "Measured", still_wet: "Still wet", check_emitter: "Check the emitter" };
const verdictWords = (status: string) => VERDICTS[status] ?? NOT_MEASURED;
const runsWords = (runs: number) => `${runs} ${runs === 1 ? "run" : "runs"} a week`;

/** The one line under the two numbers: what they mean together, or why there is no number. */
export function needSentence(need: Pick<WateringNeed, "status" | "runs_needed" | "runs_scheduled">): string {
  if (need.status === "still_wet") return "The pot was still wet when the last run started, so fewer runs may do. A number follows after a run into a drier pot.";
  if (need.status === "check_emitter") return "The last measured run did not reach the probe. Check the emitter; more runs would not help that pot.";
  if (need.status !== "needs" || need.runs_needed === null) return "No metered wall run has a usable reading before it and a day after it yet.";
  if (need.runs_needed === need.runs_scheduled) return "The schedule matches what the pots need.";
  return need.runs_needed < need.runs_scheduled ? "The schedule waters more often than the pots need." : "The schedule waters less often than the pots need.";
}
/** The probes that read outside the range at 06:00, in words. */
export function morningNotes(need: Pick<WateringNeed, "probes" | "target_low_pct" | "target_high_pct">): string[] {
  return need.probes.flatMap(({ probe, morning_pct: value }) => value === null || (value >= need.target_low_pct && value <= need.target_high_pct) ? []
    : [`${probeName(probe)} read ${formatNumber(value, 1)}% at 06:00, ${value < need.target_low_pct ? "below" : "above"} the range of ${formatNumber(need.target_low_pct)} to ${formatNumber(need.target_high_pct)}%.`]);
}

const COLUMNS: readonly TableColumn<Row>[] = [
  { key: "run", header: "Run", rowHeader: true, cell: (row) => shortDateTime(row.started_at) },
  { key: "probe", header: "Probe", cell: (row) => probeName(row.probe) },
  { key: "gal", header: "Water, gal", numeric: true, cell: (row) => formatNumber(row.gal) },
  { key: "before", header: "Before, %", numeric: true, cell: (row) => formatNumber(row.before_pct, 1) },
  { key: "hour", header: "An hour later, %", numeric: true, cell: (row) => formatNumber(row.hour_pct, 1) },
  { key: "after", header: "A day later, %", numeric: true, cell: (row) => formatNumber(row.after_pct, 1) },
  { key: "rise", header: "Rise", numeric: true, cell: (row) => formatNumber(row.rise_pct, 1) },
  { key: "fall", header: "Fall a day", numeric: true, cell: (row) => formatNumber(row.fall_pct_per_day, 2) },
  { key: "result", header: "Result", titleAside: true, cell: (row) => verdictWords(row.status) },
];

/** The wall's need beside its schedule (#2193, API-IRR-14). It proposes; only a person or Iris changes a schedule. */
export function WateringNeedPanel({ need }: { need: WateringNeed }) {
  const rows = need.runs.flatMap((run) => run.readings.map((reading) => ({ ...reading, key: `${run.started_at}:${reading.probe}`, started_at: run.started_at, gal: run.gal })));
  const number = need.status === "needs" && need.runs_needed !== null;
  return <section className="schedule-summary" aria-labelledby="sch-need-title" data-need={need.status}>
    <h2 id="sch-need-title">What the wall pots need</h2>
    <dl>
      <div><dt>Needed</dt><dd>{number ? runsWords(need.runs_needed!) : verdictWords(need.status)}</dd></div>
      <div><dt>Scheduled</dt><dd>{runsWords(need.runs_scheduled)}</dd></div>
      {need.probes.map((probe) => <div key={probe.probe}><dt>{probeName(probe.probe)} at 06:00</dt><dd>{formatValue(probe.morning_pct, "%")}</dd></div>)}
    </dl>
    <p>{needSentence(need)}</p>
    {morningNotes(need).map((note) => <p key={note}>{note}</p>)}
    <p className="meta">A proposal from the soil probes and the water meter over the last four metered runs. It changes no schedule.</p>
    {rows.length > 0 && <Details summary="Readings behind this">
      <Table label="Readings behind the watering need" caption="Soil moisture before each run and a day later" captionHidden columns={COLUMNS} rows={rows} rowKey={(row) => row.key} phone="list" />
    </Details>}
  </section>;
}

/** Reads API-IRR-14. An API from before the route answers 404: the page then shows nothing, since the web can ship first. */
export function WateringNeedSection() {
  const read = useApiRead("API-IRR-14", {}, { intervalMs: READ_INTERVAL_MS.registry });
  if (read.data) return <WateringNeedPanel need={read.data} />;
  if (!read.isError || (read.error instanceof ApiError && read.error.status === 404)) return null;
  return <PanelError thing="what the wall pots need" onRetry={() => void read.refetch()} />;
}
