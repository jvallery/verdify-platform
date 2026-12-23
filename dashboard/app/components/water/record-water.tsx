// SPDX-License-Identifier: MIT
import { DailyBars } from "../../charts/daily-bars";
import { ChartGroup } from "../../charts/legend";
import { dayHeader, formatValue } from "../../lib/format";
import type { RecordDay } from "../../lib/operator-api";
import { panelRead, useRecordDaysRead } from "../../lib/queries";
import { Details } from "../details";
import { EmptyState, Panel } from "../panel";
import { SPLIT_MEANS, irrigationGal } from "../record/record-model";
import { Table, type TableColumn } from "../table";

const gal = (value: number | null) => formatValue(value, "gal");
/** The day has not ended, or its water count is not complete: drawn lighter, with this note. */
const noteOf = (day: RecordDay) => (!day.complete ? "so far" : day.water.complete === false ? "meter count incomplete" : undefined);
const COLUMNS: readonly TableColumn<RecordDay>[] = [
  { key: "date", header: "Day", rowHeader: true, cell: (day) => <>{dayHeader(day.date)}{noteOf(day) && <span className="meta"> · {noteOf(day)}</span>}</> },
  { key: "irrigation", header: "Watering", numeric: true, cell: (day) => gal(irrigationGal(day.water)) },
  { key: "wetting", header: "Mist and fog", numeric: true, cell: (day) => gal(day.water.wetting_gal) },
  { key: "house", header: "House", numeric: true, cell: (day) => gal(day.water.house_gal) },
  { key: "total", header: "Total metered", numeric: true, cell: (day) => gal(day.water.total_gal) },
];

/**
 * The day's water from the daily record (screens section 3.3, parity W-31), beside History's per-line totals: the newest
 * complete day's watering, mist and fog, and house water, the first two per day against their 7- and 30-day means, and
 * every day of the period in a table. The record is named as the source of the day's number; it counts the metered water
 * once per day, so it can differ from the per-line totals, which come from the valves. A day with no record is a gap,
 * never zero.
 */
export function RecordWater({ from, to }: { from: string; to: string }) {
  const read = panelRead(useRecordDaysRead({ from, to }));
  const days = read.data?.days ?? [];
  const last = days.findLast((day) => day.complete && day.water.crop_gal !== null);
  const known = days.some((day) => day.water.crop_gal !== null || day.water.total_gal !== null);
  const state = read.data === null ? (read.failed ? "error" : "loading") : known ? "ready" : "empty";
  const means = read.data?.means;
  return <Panel title="The day's water, from the daily record" thing="the daily record's water" state={state} reserve="lg" onRetry={read.retry}
    link={{ to: "/record/utilities", label: "Utilities" }}
    empty={<EmptyState message="The daily record has no water for these days." />}
    foot="Source: the daily record, one row a day. House water is the rest of what the meter counted. The per-line totals above come from the valves, so the two can differ.">
    {last && <dl className="wat-record-day" aria-label={`Water on ${dayHeader(last.date)}`}>
      <div><dt>{dayHeader(last.date)}, watering</dt><dd>{gal(irrigationGal(last.water))}</dd></div>
      <div><dt>Mist and fog</dt><dd>{gal(last.water.wetting_gal)}</dd></div>
      <div><dt>House</dt><dd>{gal(last.water.house_gal)}</dd></div>
      <div><dt>Total metered</dt><dd>{gal(last.water.total_gal)}{noteOf(last) && <span className="meta"> · {noteOf(last)}</span>}</dd></div>
    </dl>}
    <ChartGroup label="Water by day"><div className="l-cols-2">
      {SPLIT_MEANS.map(({ key, label, day: value, token }) => <DailyBars key={key} title={`${label} per day`} unit="gal" token={`--eq-${token}`} format={gal} size="sm" syncKey="record-water"
        days={days.map((day) => ({ date: day.date, value: value(day), partial: noteOf(day) !== undefined, note: noteOf(day) }))}
        mean7={means?.d7?.[key]} mean30={means?.d30?.[key]} />)}
    </div></ChartGroup>
    <Details summary="Every day of the period">
      <Table label="The daily record's water" caption="Water per day from the daily record · America/Denver days" captionHidden columns={COLUMNS} rows={[...days].reverse()} rowKey={(day) => day.date} phone="scroll" />
    </Details>
  </Panel>;
}
