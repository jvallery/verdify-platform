# Platform audit, 2026-12-22

This audit asks three questions about every part of Verdify: what works, what is broken, and what can be improved. It
covers the climate, the controller, watering and feeding, energy, water and cost, the data, the daily review, the
dashboard, the API and the lab site, security, recovery, alerts, and the way changes reach production.

The figures were read on 2026-12-22, unless a line says otherwise. Clock times are America/Denver (MST). "Estimate"
marks a figure that rests on a model and not on a reading. The work that follows from the audit is in
[#2179](https://github.com/jvallery/verdify-platform/issues/2179). Findings about security that are not fixed yet are
followed up privately and are only mentioned here in general terms.

> Since 24 December 2026 the open work is in the task list on
> [tasks.vallery.net](https://tasks.vallery.net/projects/128), the system of record. The issues named in this audit are
> closed and stay as history.

## 1. Answer in short

**The platform is dependable; the plants are not yet well looked after.** The controller, the record and the backups do
their jobs. But the wall pots got no automatic water for 35 days, the fertilizer line passed almost none in its last
runs in May, the hydroponic reservoir is far out of range, and no message about any of it reached the owner before the
evening of 22 December. The system measures its own machinery every second and the plants never.

| Part | Grade | What works | What is broken or weak |
|---|---|---|---|
| Controller | B | No crash in 82 days. It held the house alone for 196 minutes without a network. | The intake probe goes blind below freezing, and the wall probes would too. Free memory falls to 4 KB when a link stalls. |
| Data | B | Since 4 December 1,439 to 1,440 climate rows a day, none rejected. Stored relay times and water equal the raw events. | Old readings were being deleted. A sensor counts as healthy if it sends any number. |
| Backup and recovery | B | Every restore test passed. The two restores to a chosen moment lost 4 and 5 seconds. | The way back into service is not written down. Nor is what to do when the house gets cold. |
| Climate | C | Since 19 November the house average was never too hot, never near freezing, and in band 78 % of the time. | On the walls themselves it is 21 (north and west), 40 (south) and 67 % (east). Fogger and drying vent undo each other. |
| Energy, water, cost | C | Meter and model agree within 4 %. | One power reading in seven is refused. The largest cost, gas, is a guess. |
| Dashboard | C | No restart, no server error. A click reaches the controller in 3.4 seconds. | It never says "no water for N days". The headline "crop water" rose while the wall got none. |
| API and lab site | C | Since 26 November the lab site answered 99.99 % of the time, the API 99.6 %. | More than half of the lab site's own pages still use the words of an AI planner that was retired on 16 November. |
| Security | C | Every production container is restricted and pinned. No image has a serious known flaw with a fix waiting. | Some access rights are wider than they need to be. The details are followed up privately. |
| Alerts and releases | C | Both real outages sent a phone message. Half of the changes are live within 1.1 hours of the merge. | Of 28 urgent messages, 18 needed no action. Fifteen test files never run. |
| Watering and feeding | D | The orchid mist ran every day; 31 of 34 windows were complete. | Wall drip 0 of 20, feed 0 of 15. Reservoir pH 4.5 and nutrient strength 3,714 µS/cm. |
| Daily review | C | 37 of 37 written, and all 750 figures match the stored record. | It named the missing water 28 times, never in the first paragraph, never with the cause. |

Grades: A needs nothing, B works with small gaps, C works with a gap that matters, D misses its purpose.

**What matters most, in this order**

1. The owner has to hear about it when plants get no water or the house gets cold
   ([#2180](https://github.com/jvallery/verdify-platform/issues/2180),
   [#2181](https://github.com/jvallery/verdify-platform/issues/2181)).
2. The next controller update ([#2121](https://github.com/jvallery/verdify-platform/issues/2121)): probes that work
   below freezing, and a climate held on the median of the four walls
   ([#2182](https://github.com/jvallery/verdify-platform/issues/2182),
   [#2184](https://github.com/jvallery/verdify-platform/issues/2184),
   [#2185](https://github.com/jvallery/verdify-platform/issues/2185)).
3. Water by measurement and not by habit ([#2193](https://github.com/jvallery/verdify-platform/issues/2193)), and the
   first attended fertilizer run ([#1974](https://github.com/jvallery/verdify-platform/issues/1974)).
4. Delete what is left of the retired planner: pages, tools, lessons, scripts.

## 2. What works

- **The climate law holds.** Since 17 November, its first full day, the house average has stayed between 58.2 and 83.4
  °F. In the coldest spell (13 °F outside) the furnace ran at most 75 % of any six hours, so there is reserve.
- **The controller needs nobody.** On 28 November it lost the network for 196 minutes and restarted by itself after a
  loss of power. The house stayed between 61.2 and 69.4 °F. Of the 415 minutes missed since 26 November, 401 were filled
  in afterwards.
- **Commands are followed.** The heater relay matched its power reading in every one of 5,261 checks. Watering programs
  were confirmed by the controller after a median of 16 seconds.
- **The record of relays and daily water is true.** Relay starts and run times equal the raw events on 385 of 385
  relay-days. Daily water differs by at most 3 gallons.
- **Backups are real.** 29 of 29 nightly copies succeeded, and all nine restore tests passed. When the database's
  machine was lost on 30 November, the database was back after 100 seconds.
- **Phone messages go out.** No urgent message failed to send in December.

## 3. What is broken

Ordered by what it does to the plants.

1. **The wall pots got no automatic water from 17 November to 22 December.** The orchids' mist program kept the single
   watering engine reserved from about 10:45 to 19:15. The wall runs were planned inside that window, waited, and
   lapsed: 20 of 20 plain runs and 15 of 15 feeds. Since 26 November the south pot dried from 61.8 to 39.7 % soil
   moisture; the west pot's probe is stuck. The south pot is dry, not in danger. The new time (10:19) and an alert for
   missed runs are live since 22 December (#2164), and the first run is due on 23 December
   ([#2162](https://github.com/jvallery/verdify-platform/issues/2162)). An alert that was acknowledged still stays
   silent when the next run fails too ([#2180](https://github.com/jvallery/verdify-platform/issues/2180)).
2. **The fertilizer line passes no water.** All 45 automatic feeds from 19 to 30 May delivered at most a little water in
   the first two minutes and then nothing. The feed is switched off, and the first run needs a person beside it
   ([#1974](https://github.com/jvallery/verdify-platform/issues/1974)).
3. **The hydroponic reservoir is far out of range.** pH 4.5 instead of 5.5 to 6.5, and nutrient strength 3,714 µS/cm
   where leafy greens want 1,000 to 1,400. The pH has been too low since 30 November. Nothing reported it
   ([#2183](https://github.com/jvallery/verdify-platform/issues/2183)).
4. **A cold house reaches the phone only at 40 °F.** In a simulated heating failure on 177 winter evenings, the house
   falls under 55 °F, where orchids suffer, on 150 to 163 of them, but under 40 °F on only 5 to 93
   ([#2181](https://github.com/jvallery/verdify-platform/issues/2181)).
5. **Below 32 °F every air probe reads nothing.** Only the intake probe has shown it so far. If the house itself ever
   froze, the controller would lose its sight and keep the furnace off
   ([#2182](https://github.com/jvallery/verdify-platform/issues/2182)).
6. **The house average hides three cold walls.** The south probe sits in heated air: at night it peaks 12 °F above the
   others about four minutes after a burn. North, west and east are too cold for 67.5, 41.5 and 22.4 % of the time,
   typically by 1 to 2 °F; the coldest wall minute was 54.7 °F
   ([#2184](https://github.com/jvallery/verdify-platform/issues/2184)).
7. **The fogger and the drying vent undo each other.** 64 to 66 % of the fog bursts start while the vent is open to dry
   the house ([#2185](https://github.com/jvallery/verdify-platform/issues/2185)).
8. **Nothing measures how the plants are.** Of 2,559 plant observations none holds a plant value. The camera review
   repeats what it is told: it saw one plant in 485 of 485 pictures while the register listed it, and in 0 of 241
   afterwards ([#2195](https://github.com/jvallery/verdify-platform/issues/2195),
   [#2196](https://github.com/jvallery/verdify-platform/issues/2196)).
9. **Figures that mislead.** Electricity reads 14 % low
   ([#2200](https://github.com/jvallery/verdify-platform/issues/2200)). A fifth of December's water counts as house use
   but was mist and fog ([#2201](https://github.com/jvallery/verdify-platform/issues/2201)). A public chart shows the
   indoor dew point as the outdoor one ([#2209](https://github.com/jvallery/verdify-platform/issues/2209)).

## 4. Climate

33 full days from 19 November to 21 December, mean 39 °F outside. "In band" means temperature and humidity (VPD) are
both inside the owner's band. A night "dried out" when the air was dry enough for at least four of the six hours after
midnight.

| Figure | Value | Compare |
|---|---:|---|
| In band, house average | 77.9 % | 56.3 % from 6 to 13 November (warmer, another band) |
| In band, north / west / east / south wall | 21 / 21 / 67 / 40 % | |
| Too cold / too humid / too dry / too hot, house average | 9.9 / 15.1 / 0.3 / 0.0 % | |
| Nights that dried out, house average | 28 of 34 | 0 of 29 before the law, without the south probe |
| Nights that dried out, on north, west and east alone | 6 of 34 | 0 of 29 on the same walls, in damper weather |
| Relay starts | 127 a day | 69 a day from 6 to 13 November, which was milder |
| Furnace starts | 43 a day | 38 to 46 last winter at the same outdoor temperature |
| Gas at equal weather | 1.6 to 2.5 therms a day more | than the old build this autumn; estimate from burner hours |
| Metered electricity, scaled up for the refused readings | 29 kWh a day | unchanged |

**Is the new law better than the old build?** The house average says yes, but part of that gain came from a probe that
had returned. On the same three walls and the same band the record reads:

| Period | Outdoor mean | In band, mean of the three walls |
|---|---:|---:|
| Old build, south probe absent | 51 °F | 57 % |
| Old build, south probe back | 43 °F | 40 % |
| New law, before the daily mist program | 45 °F | 62 % |
| New law with the mist program | 39 °F | 39 % |

At equal weather the three walls are no better than before the law (−9 to +7 points), with more relay starts and more
gas. Before the mist program the law did better, but that was less than two days: a good sign, no proof. Two things
stand in its way: the south probe steers the house, and the orchids' mist ran into the evening. Both are decided: the
mist window will end in the afternoon ([#2162](https://github.com/jvallery/verdify-platform/issues/2162)), and the wall
median comes with the next controller update. The mean of the three walls should then reach about 70 %, north and west
alone 43 and 50 %. The south wall gets hotter and drier and falls from 40 to 32 % (all estimates).

**Spring.** In the weather of March to May 2026, today's law would hold the band for about 80 % of the time (estimate).
The recorded share was 25 % by the same band, but the old build had other targets and, until late May, a dead electric
heater. The largest single gain left is a rule for damp, mild nights, when the house is too humid but a little too cool
to start drying ([#2186](https://github.com/jvallery/verdify-platform/issues/2186), about 3 points). The drying cost
limit is right for the winter and should rise from 0.7 to 0.85 kWh per kg of water by 1 April
([#2192](https://github.com/jvallery/verdify-platform/issues/2192)). The law has never had to cool; the first day that
asks for it should come in mid-March ([#2120](https://github.com/jvallery/verdify-platform/issues/2120)).

## 5. Controller

| Figure | Value | Limit |
|---|---:|---:|
| Crash restarts since 1 October | 0 (about 78 from July to then) | 0 |
| Longest control pass | 75 ms | 250 ms |
| Lowest free memory since start | 3.9 KB | 16 KB, and never under 6 KB |
| Clock valid | 49,867 of 49,867 readings | all |
| Missed minutes filled in after a link loss | 401 of 415 | |

Memory is a margin and not an emergency: it fell under 9 KB seven times since October without a crash. Code of a retired
experiment still runs every second and can go ([#2188](https://github.com/jvallery/verdify-platform/issues/2188)). A
lamp command that was lost with a connection left both light circuits on for 2.6 hours on 7 December
([#2190](https://github.com/jvallery/verdify-platform/issues/2190)). The drying meter counts a third of the air a run
moves, so the price it shows is too low ([#2189](https://github.com/jvallery/verdify-platform/issues/2189)).

The next update ([#2121](https://github.com/jvallery/verdify-platform/issues/2121)) is smaller than its issue said, and
no control code differs between the running build and `main`. What blocks it today are the two unresolved watering
alerts. The wall line's closes after its first metered run; the one of the switched-off feed line cannot
([#2180](https://github.com/jvallery/verdify-platform/issues/2180)).

## 6. Watering, feeding and plants

| Figure | Value |
|---|---:|
| Plain wall runs delivered, 18 November to 21 December | 0 of 20 |
| Feeds delivered, 19 November to 22 December | 0 of 15 |
| Orchid mist windows completed | 31 of 34 |
| Orchid mist pulses after sunset | 33 % |
| South pot, soil moisture | 61.8 → 39.7 % (dry alarm at 20 %) |
| West pot, soil moisture | exactly 100 % since 25 November: the probe is stuck |
| Hydroponic reservoir | out of range on 103 of 104 measured days from April to September, and every day since 26 November |
| Fogger line | 0.87 gallons a minute, documented 0.26 |
| Water used with every valve closed, at night | 1 gallon in 35 days |

**How much water do the pots need?** Less than the schedule gives, as far as the one pot with a working probe can tell.
The south pot loses about 6 points of moisture a week. One 10-minute run moves about 38 gallons and should bring 7 to 9
points (estimate, 3 to 14). Four runs a week would be several times what is lost. The owner decided that measurements
set the schedule: the first metered runs are read on #2162, and the rule then becomes part of the platform
([#2193](https://github.com/jvallery/verdify-platform/issues/2193)).

**The reservoir** is a pattern and not an accident. After every refill this year the pH fell from about 6 to between 4.3
and 4.9 within one to three weeks ([#2183](https://github.com/jvallery/verdify-platform/issues/2183)).

**The orchid mist has a blind spot.** The new alert accepts any flow during the mist window as proof. On 34 of 34 days
the fogger alone gave that proof, so a blocked mister would go unnoticed
([#2180](https://github.com/jvallery/verdify-platform/issues/2180)).

**What is still unknown** is the state of the plants themselves. A weekly look with three facts, how many are alive, new
growth, better or worse, is the cheapest measurement there is
([#2195](https://github.com/jvallery/verdify-platform/issues/2195)).

## 7. Energy, water and cost

Modelled cost of 2026 up to 22 December: $1,666. Gas $709, lamps $354, electric heat $288, water $238, fogger and fans
$77. In December about $11 a day, half of it gas. All of these are estimates, because gas and lamps are on no meter
here.

| Figure | Value |
|---|---:|
| Meter against model on 55 complete days | 1,585 against 1,648 kWh (−4 %) |
| Power readings accepted | 85.6 %; 99.1 % with two seconds of tolerance |
| "House use" since 18 November that was mist or fog | 446 of 482 gallons |
| Days without an electricity price, although the use is known | 96 |
| Light at the light meter | 4 mol a day; the orchids' target is 14 |

- **Gas** rests on the furnace's nameplate, while the project's own reference takes 20 % off. Timing one turn of the gas
  meter settles it. The lamps are counted as 34 in one place and 15 in another
  ([#2205](https://github.com/jvallery/verdify-platform/issues/2205)).
- **A repair script would have done harm.** `scripts/reconcile-derived-history.py` was meant to fill blank days and
  would erase run hours, energy and prices for 438 days. It must not be run and is deleted first
  ([#2202](https://github.com/jvallery/verdify-platform/issues/2202)).
- **The fogger's line passes about three times its rated water.** Turning it down saves about 27 gallons a day
  (estimate).
- **The light meter** may hang where the lamps do not reach. It has to be moved to the orchids before anybody draws a
  conclusion.

## 8. Data

- **Good:** nine gaps over five minutes remain in 60 days, none since 30 November. No row rejected in the last 18 days.
  At today's growth the volume lasts about 2.7 more years.
- **Readings were being deleted after 365 days.** The rule has been switched off since 22 December, and that evening the
  climate readings from 5 August to 17 December 2025 came back from an old copy: 106,985 rows. On 121 of the 122 days
  with readings they match the daily records within 0.1 °F. The 288,272 power readings of the same weeks are saved and
  follow with [#2200](https://github.com/jvallery/verdify-platform/issues/2200)
  ([#2221](https://github.com/jvallery/verdify-platform/issues/2221)).
- **Gaps of 10 to 15 minutes in the alerts.** Rebuilding a view that almost nothing reads blocks the alert check while
  the database is copied: eight checks lost on 7 of 16 nights
  ([#2203](https://github.com/jvallery/verdify-platform/issues/2203)).
- **Sensors nobody can trust** count as healthy: the west soil probe, the south soil pH and the carbon dioxide reading
  ([#2197](https://github.com/jvallery/verdify-platform/issues/2197)).
- Three fifths of the database is event ledgers that almost nothing reads
  ([#2204](https://github.com/jvallery/verdify-platform/issues/2204)).

## 9. Daily review and automation

The review is reliable as a report: 37 of 37 days on the first attempt, and all 750 figures match the stored record. Its
electricity is about 15 % too low, because it quotes the incomplete reading
([#2200](https://github.com/jvallery/verdify-platform/issues/2200)). It is weak as a warning. It is not told what the
drip lines delivered and gets only the alerts of the last 24 hours, so a lasting fault leaves its input on the second
day, and the order of its text puts the owner's items last
([#2198](https://github.com/jvallery/verdify-platform/issues/2198)). Its memory of lessons holds eleven copies of one
wrong lesson and its search finds none of them, yet the reviewer reads one every day. The owner decided to remove the
memory, together with the reviewer's tools for watering and for closing alerts
([#2199](https://github.com/jvallery/verdify-platform/issues/2199)).

The heavier machinery behind it, a full agent gateway for one short text a day, stays by the owner's decision of 6
November.

## 10. Dashboard

| Figure | Value |
|---|---:|
| Restarts and server errors, 26 November to 22 December | 0 and 0 |
| Click to command, measured in November | 3.4 s (median); none of 32 failed |
| Stored figures against raw readings | equal for relays and water; electricity within 1.8 %, because this daily figure makes up for the refused readings |
| Daily water chart, 30 and 90 days | 4.5 and 6.2 s; the browser gives up at 6 s (#2118) |

It answers "is the house safe", "what broke" and "what changed" well. It misleads on water, because the headline adds
mist to irrigation ([#2194](https://github.com/jvallery/verdify-platform/issues/2194)). Nine of its reads are in no
release check ([#2207](https://github.com/jvallery/verdify-platform/issues/2207)). The advice on its size: add no new
views, and delete one when it next needs real work and nobody can name its reader.

## 11. API, charts and lab site

- **The lab site explains a system that no longer exists.** 26 of its 45 pages outside the plan archive use the words of
  the retired planner, and at least 12 say that an AI writes settings. The planner wrote its last setting on 16
  November. The owner asked for a complete rework ([#2224](https://github.com/jvallery/verdify-platform/issues/2224)).
- **A public route failed on every call for five months.** Crop health broke with a release in July and was repaired on
  22 December (#2167). From 24 November to 19 December nobody called it, and when calls failed after that, no alert was
  raised. A check after each release will find such a fault
  ([#2207](https://github.com/jvallery/verdify-platform/issues/2207)).
- **Routes contradict each other:** 0 active crops on three of them and 2 on two others
  ([#2208](https://github.com/jvallery/verdify-platform/issues/2208)).
- **Charts and cards that cannot be right:** an outdoor dew point above the outdoor temperature, minus 1,370 watts,
  "Reboots 146" where 2 is correct, and three cards that always read "No data"
  ([#2209](https://github.com/jvallery/verdify-platform/issues/2209)).
- About 34 of 43 public read operations have no regular caller
  ([#2210](https://github.com/jvallery/verdify-platform/issues/2210)).
- **The contact form tells the sender "received" and sends no mail.** The repair is prepared
  ([#2222](https://github.com/jvallery/verdify-platform/issues/2222)).
- One launch video makes up 370 of the 475 MB that every publication ships, every 15 minutes.

## 12. Security

- **Good:** all 27 production containers are restricted and pinned by digest. All six public hosts enforce HTTPS. No
  image has a high or critical finding with a fix waiting. The key-protected write routes of the public API accepted
  nothing in 30 days.
- **To tidy up:** some access rights are wider than they need to be. They are followed up privately until they are
  fixed. The scan of the software images lists 2,712 flaws that their makers have not fixed yet. It counts each again
  for every container; two images hold 76 % of the list.
- The owner confirmed that the public cameras and charts stay public, and that the MCP server stays closed to outside
  clients.

The checks were a review of the code and plain reads of public addresses. No attack was tried.

## 13. Backup, recovery and emergencies

| Loss | Data lost | Back after |
|---|---:|---:|
| The database's machine | none | 100 s (real loss), 88 s (drill) |
| The database volume, to a checked copy | 4 and 5 s in two tests; about 5 min at worst (estimate) | 175 and 263 s |
| The same, back in service | | never measured ([#2213](https://github.com/jvallery/verdify-platform/issues/2213)) |
| The whole site | 20 to 30 min (estimate) | never measured |
| The controller board | none of the stored record | no written way, no spare known ([#2206](https://github.com/jvallery/verdify-platform/issues/2206)) |

If the controller itself fails, nothing heats the house. There is no thermostat behind it; the owner accepted that on 4
November.

**If the heating fails** (simulated on last winter's weather): when the gas furnace alone fails in the evening, the
house passes 55 °F after about four hours, without any power after under three, and in the coldest spell after about
one. With the gas furnace off, the electric heater alone lifts the house by only 5.5 to 10.7 °F, and the house freezes
in about one of seven cold spells (0 to 3 in the simulation). Without any power it is three or four after two or three
days. A second small heater would not change that; about 7 kW would. The cheapest plan is to carry the orchids indoors
at 55 °F and the canna lilies at 40 °F. In the coldest spell about three hours pass from the new message to 40 °F, and
about ten to freezing (simulated, gas off, range 2 to 9.5 and 6 to 34 hours). A page with these steps belongs behind the
new alert ([#2206](https://github.com/jvallery/verdify-platform/issues/2206)).

The nightly copies are gone after about two months ([#2214](https://github.com/jvallery/verdify-platform/issues/2214)).
The old copy in section 8 is a leftover of the former server.

## 14. Alerts, releases and tests

- **Alerts.** Of 28 urgent messages from 26 November to 22 December, 18 needed no action. Rules changed on 22 December
  silence half of them already. A phone message names only a code, for example "temp_safety (1 open)", and not whether
  the house is too cold or too hot; plain titles are planned. The "relay stuck" warning was wrong 16 of 16 times
  ([#2187](https://github.com/jvallery/verdify-platform/issues/2187)). When the false ones are gone, one message a day
  about warnings that have stood for days can start. The owner wants it; the second review advised against it, because
  today it would come almost every day.
- **Releases.** A change to a host service is live 1.1 hours after its merge (median). The digests are kept twice and
  joined by hand ([#2218](https://github.com/jvallery/verdify-platform/issues/2218)).
- **Tests.** Checks take 15.7 minutes (median); one run in twenty takes about 78 or more. One simulation fills the
  longest job, although its input changed in 1 of 193 merges
  ([#2216](https://github.com/jvallery/verdify-platform/issues/2216)). Fifteen test files with 103 tests run nowhere
  ([#2215](https://github.com/jvallery/verdify-platform/issues/2215)).
- **Leftovers.** 61 one-off scripts and their tests can go
  ([#2219](https://github.com/jvallery/verdify-platform/issues/2219)), and Python packages should be locked
  ([#2217](https://github.com/jvallery/verdify-platform/issues/2217)). A list of small corrections is in
  [#2235](https://github.com/jvallery/verdify-platform/issues/2235).

## 15. Owner's decisions of 22 December

| Question | Decision |
|---|---|
| Minute readings | Keep forever, and bring back what was deleted |
| A cold house | Phone alert under 55 °F for 15 minutes |
| Orchid mist | Same water, but the window ends in the afternoon |
| Which reading steers the climate | The median of the four wall probes |
| Wall watering | Measurements set the schedule |
| Hydroponic reservoir | Out of range raises an alert |
| Lasting warnings | One phone message a day, in a chat of the greenhouse's own |
| Plants | A weekly look: alive, new growth, better or worse |
| Daily reviewer | Lesson memory and its tools for watering and closing alerts are removed |
| Public cameras and charts | Stay public |
| Contact form | Stays, and its messages reach the owner by e-mail |
| MCP server | Stays closed to outside clients |
| Lab site | Rework it completely, so that it describes the real greenhouse |

## 16. The backlog

Every finding that is worth fixing is one of the 47 issues below, in the order in which they help. They are linked under
[#2179](https://github.com/jvallery/verdify-platform/issues/2179), which also says which waits for which. P1 comes
first, P3 when there is time. Work outside this repository (alert rules, the shared proxy, stored secrets, off-site
copies) and the tightening of access rights are followed up by the maintainer.

| Issue | What | Priority |
|---|---|---|
| **First: protect the plants and the data** | | |
| [#2180](https://github.com/jvallery/verdify-platform/issues/2180) | Watering alert: ring only for lines that should run, and ring again at the next missed run | P1 |
| [#2181](https://github.com/jvallery/verdify-platform/issues/2181) | Phone alert when the greenhouse stays under 55 °F for 15 minutes | P1 |
| [#2221](https://github.com/jvallery/verdify-platform/issues/2221) | Keep minute-by-minute climate and power readings forever, and bring back the deleted 19 weeks | P2 |
| [#2202](https://github.com/jvallery/verdify-platform/issues/2202) | Cost history: delete the repair script that would erase it, then fill the blank days | P2 |
| **The next controller update** | | |
| [#2121](https://github.com/jvallery/verdify-platform/issues/2121) | Next controller release: probes below freezing, wall median, no fog while drying | P1 |
| [#2182](https://github.com/jvallery/verdify-platform/issues/2182) | Controller: read the air probes as signed values, so that they work below freezing | P2 |
| [#2184](https://github.com/jvallery/verdify-platform/issues/2184) | Controller: hold the climate on the median of the four wall probes | P2 |
| [#2185](https://github.com/jvallery/verdify-platform/issues/2185) | Controller: do not fog while the house is drying, or for ten minutes after | P2 |
| [#2189](https://github.com/jvallery/verdify-platform/issues/2189) | Controller: count all the air of a drying run | P3 |
| [#2188](https://github.com/jvallery/verdify-platform/issues/2188) | Controller: delete the retired experiment code | P3 |
| [#2190](https://github.com/jvallery/verdify-platform/issues/2190) | Send a lamp command again when its connection returns | P3 |
| [#2186](https://github.com/jvallery/verdify-platform/issues/2186) | Controller: on damp, mild nights heat the house up to the drying line | P2 |
| [#1974](https://github.com/jvallery/verdify-platform/issues/1974) | Jason: attend a first production run of fertilizer, mist window and fog run-once before 2027-03-01 | P2 |
| [#2223](https://github.com/jvallery/verdify-platform/issues/2223) | Build the controller firmware with ESPHome's own toolchain before PlatformIO is removed | P3 |
| **The next host release** | | |
| [#2118](https://github.com/jvallery/verdify-platform/issues/2118) | Next host release: retired roles, water days, slow reads, dead sensors, old plan views | P2 |
| [#2120](https://github.com/jvallery/verdify-platform/issues/2120) | Measure what the climate law costs and holds, and compare the production Application server-side | P3 |
| [#2200](https://github.com/jvallery/verdify-platform/issues/2200) | Accept power readings whose time stamp leads by up to two seconds | P2 |
| [#2201](https://github.com/jvallery/verdify-platform/issues/2201) | Book a gallon to the valve that closed last | P2 |
| [#2203](https://github.com/jvallery/verdify-platform/issues/2203) | Make v_climate_merged a plain view, so that the nightly dump stops blocking the alert check | P2 |
| [#2204](https://github.com/jvallery/verdify-platform/issues/2204) | Database housekeeping: shorter event ledgers and a record of slow queries | P3 |
| [#2205](https://github.com/jvallery/verdify-platform/issues/2205) | Use the measured gas rate and the real number of shelf lamps | P3 |
| **Water and plants** | | |
| [#2162](https://github.com/jvallery/verdify-platform/issues/2162) | Restore verified plant watering: schedule starvation, root coverage and probe validity | P1 |
| [#2193](https://github.com/jvallery/verdify-platform/issues/2193) | Set the wall drip's days from measured soil moisture | P2 |
| [#2183](https://github.com/jvallery/verdify-platform/issues/2183) | Hydroponic reservoir: warn after a day out of range, and ring the phone before it harms the plants | P2 |
| [#2194](https://github.com/jvallery/verdify-platform/issues/2194) | Dashboard: say how long a zone has had no water, and show watering apart from mist | P2 |
| [#2195](https://github.com/jvallery/verdify-platform/issues/2195) | A weekly plant check: alive, new growth, better or worse | P2 |
| [#2196](https://github.com/jvallery/verdify-platform/issues/2196) | Plant photos: keep the picture and a plain caption, drop the health score | P2 |
| **Warnings and the daily review** | | |
| [#2187](https://github.com/jvallery/verdify-platform/issues/2187) | Remove the greenhouse warnings that are wrong, so that the rest can be trusted | P2 |
| [#2197](https://github.com/jvallery/verdify-platform/issues/2197) | Say which sensors cannot be trusted, and leave them out of the answers | P3 |
| [#2198](https://github.com/jvallery/verdify-platform/issues/2198) | Daily review: start with what needs the owner, and see every open alert with its age | P2 |
| [#2199](https://github.com/jvallery/verdify-platform/issues/2199) | Daily reviewer: a fixed list of read tools, and no lesson memory | P2 |
| **Emergency and recovery** | | |
| [#2206](https://github.com/jvallery/verdify-platform/issues/2206) | Two emergency pages: "The house is cold" and "The controller is dead" | P2 |
| [#2213](https://github.com/jvallery/verdify-platform/issues/2213) | Recovery: write and rehearse how a restored database goes back into service | P3 |
| [#2214](https://github.com/jvallery/verdify-platform/issues/2214) | Keep one full database copy a month for two years | P3 |
| **Public side** | | |
| [#2222](https://github.com/jvallery/verdify-platform/issues/2222) | Contact form: messages reach the owner by e-mail | P2 |
| [#2224](https://github.com/jvallery/verdify-platform/issues/2224) | Lab site: eleven pages that match the greenhouse, kept in Git (with six issues of its own) | P2 |
| [#2208](https://github.com/jvallery/verdify-platform/issues/2208) | Public API: one crop count, one health result, real zone temperatures, and a plain "unavailable" | P2 |
| [#2209](https://github.com/jvallery/verdify-platform/issues/2209) | Fix the public charts and cards that are wrong or always empty | P3 |
| [#2210](https://github.com/jvallery/verdify-platform/issues/2210) | Remove the API routes that nobody calls | P3 |
| **Releases and tests** | | |
| [#2207](https://github.com/jvallery/verdify-platform/issues/2207) | Release check: read every public data route and every dashboard page's data once | P2 |
| [#2215](https://github.com/jvallery/verdify-platform/issues/2215) | Run the 15 test files that no check runs | P2 |
| [#2216](https://github.com/jvallery/verdify-platform/issues/2216) | CI: run the full weather-year simulation only when its inputs change, and every night | P3 |
| [#2217](https://github.com/jvallery/verdify-platform/issues/2217) | Lock the Python packages of the host images | P3 |
| [#2218](https://github.com/jvallery/verdify-platform/issues/2218) | Keep the release digests in one place | P3 |
| [#2219](https://github.com/jvallery/verdify-platform/issues/2219) | Delete the 61 finished one-off scripts and their tests | P3 |
| [#2235](https://github.com/jvallery/verdify-platform/issues/2235) | Small corrections from the platform audit | P3 |
| **In spring** | | |
| [#2192](https://github.com/jvallery/verdify-platform/issues/2192) | Jason: decide whether the drying cost limit rises to 0.85 before 1 April 2027 | P3 |

## 17. Found and left alone

These findings are true and get no issue, for the reason given.

- **A short network drop every night at about 03:06.** It affects the whole house, and no reading is lost. Tying the
  controller to one access point would take away its way out when that one pauses.
- **Starting the furnace half a degree earlier.** It would cut the cold minutes by about half (estimate). Most of them
  follow a drying run, though, and the wall median and the fog rule change those first. Worth another look after 14 days
  with both.
- **139 database objects that look unused.** The list is not safe to act on: every release calls one of them. The gain
  is 7 MB.
- **Two outside checks that can mislead.** One was corrected on the evening of the audit. The other is right as it is,
  because a second alert is built on it.

## 18. Not checked

- The dashboard was judged from its code, its data and its end-to-end tests, and not by eye in a signed-in browser.
- The audit worked from data and pictures, without a visit. Valves, emitters, flow at the pots, probe positions, the gas
  rate and the number of lamps are open and on the owner's list of jobs on site.
- Whether one 10-minute run raises the south pot by 2 points or more is known only after 23 December.
- The 15 forgotten test files were not run, so some of them may fail.
- Whether one plain model call could write the daily review as well as the gateway does was not tested.
- No failure of gas or power was tried: the hours in section 13 come from a simulation. What keeps running in a power
  cut was not checked on site.
- The reservoir probe was never compared with a second meter.

## 19. How it was done

Eleven AI agents each took one part and wrote 110 findings with a source for every figure. A second group, working from
the sources and not from the first group's conclusions, tried to refute each one: 35 were confirmed as written and 75
were corrected in a figure, a cause or the scope. None was refuted as a whole. The corrections are applied here. Of the
proposed fixes, 78 were changed and six rejected as harmful or of no use. Two of the six are the daily message that the
owner wants all the same (section 14). Three questions that stayed open, the size of a watering, a failure of the
heating and the coming spring, were then worked out by one agent each, without a second check. Everything was read-only:
no setting, schedule or device was changed for the audit. That evening, on the owner's decision, the rule that deletes
old readings was switched off.

Data: climate, relay, energy and water records up to 22 December 2026, the logs and metrics of the last 30 days, the
code at `bbeef3ba` and the open issues of that day.
