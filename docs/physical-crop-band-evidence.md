# Physical crop-band evidence boundary (#371)

`fn_planner_scorecard` contract 3 (migration 309, #1623) carries one temperature/VPD
measurement: `compliance_pct`, the share of 5-minute house-average buckets inside the
served house band. The graded controller credit (`compliance_v2_*`) is retired. Neither
is a physical crop-band outcome.

The MCP scorecard carries a **separate** typed physical crop-band field. It
returns `publication_not_qualified` with no physical percentage for every day
without a published revision. The MCP
server at migration 259 selects the ordinary login `verdify_mcp_runtime_login`;
verify that login in the live pod after the migration and Secret bootstrap sync.
No table grant, in-database validity flag, or hash can independently authenticate
a physical probe revision. Migration 274 added the append-only table
`physical_crop_band_revisions`, its writer `fn_publish_physical_crop_band_evidence`,
which only the database owner can call, and the reader behind the MCP field,
`fn_physical_crop_band_evidence`. It seeded no rows, and no service or job calls
the writer. There is no historical backfill and no planner reward term.

The typed `fixed-panel-crop-band-v1` diagnostic describes the future
qualification contract: immutable crop targets as of each evaluated bin, a
fixed north/east/west panel of fresh probes, a complete Denver local-day
15-minute window, axis and joint eligible denominators, high/low panel-mean
miss counts and mean outside distances, and the worst measured zone. Every
eligible axis panel mean is in band, low or high, so its high/low miss counts
must partition its out-of-band bins. The joint means are recalculated on the
shared six-field sample slots; their pass count can exceed either separate
axis pass count. A measured zone can miss while the three-zone panel mean
passes. This is a sampled-bin measure, not continuous exposure. Validating a
diagnostic's internal shape does not authenticate its source.

The September 4 analysis in #823 used a hypothetical house reference because
historical crop targets and probe freshness were unavailable. Its 28.125%
figure is counterfactual, not physical compliance. The September 4 and 25
observed-minute backfills had zero jointly eligible minutes because their
latest setpoint-log bounds were invalid; they do not imply zero physical
compliance.

#371 remains open for a separately authenticated producer and source-to-live
validation before any physical result can be published. The center probe,
DLI, gas, resource-cost outcomes,
and experiment endpoint are unavailable.
