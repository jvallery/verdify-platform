# Greenhouse recording quiet mode

Quiet mode is a timed note that somebody is recording in the greenhouse. It changes no setpoint, no band and no switch,
and it stops no equipment. The controller goes on as always: fans, vent, heat, irrigation and lamps can all start.

## Commands

```bash
make greenhouse-quiet-on QUIET_MINUTES=30
make greenhouse-quiet-status
make greenhouse-quiet-off
```

`QUIET_MINUTES` defaults to 30, and 240 is the most the tool accepts. The tool writes to the database that `DB_DSN`, or all
of `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` and `DB_NAME`, name. Without them it takes `localhost:5432`.

With `--lights-off` the tool also asks the setpoint server on `127.0.0.1:8200` to switch the two lamp circuits off, once:

```bash
python3 scripts/greenhouse-quiet-mode.py enable --minutes 30 --lights-off
```

Nothing holds the lamps off after that, and nothing switches them on again when the time is over.

## What it writes

Rows in `system_state`: `recording_quiet_mode`, `recording_quiet_until`, `recording_quiet_reason` and
`recording_quiet_restore`. The last one is always empty now. Older versions kept the setpoints there that they had
overwritten. The dispatcher reads the rows, and when the time is over it writes that the mode has expired.

## What makes the greenhouse quieter

- **Mist and fog** pause while somebody is seen in the greenhouse, if the operator switch `sw_occupancy_inhibit` is on. The
  controller does this by itself, with or without quiet mode, for at most an hour a visit. That
  holds for all mist and fog, also for the fog against dangerous heat.
- **Irrigation** is paused for each line, or for all of them, on the dashboard's Water page.
- **Lamps** are switched on the dashboard's Equipment page.
- **Fans, vent and heat** follow the band and have no quiet setting.
