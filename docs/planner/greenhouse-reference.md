# Greenhouse Operational Reference

What stands, runs and grows in the greenhouse on December 23, 2026. In brackets, how a number is known: **measured**
(own probes and meters), **taped** (April 2026), **maker** (label or data sheet), **notes** (the owner's, spring of
2026), **owner** (his word) or **calculated**. "House" is the average of the wall probes. Since the first controller
update (`1b062c2f`) the controller goes by their middle value instead, about 1 F lower. The band, the schedules and the
crop register change: read them from the live system.

## Physical

- Longmont, Colorado, 5,090 ft (notes). The air is 17% thinner than at sea level (calculated), so fans and burner do
  less than their labels say.
- A long hexagon: 339 in long, 164 in wide, walls 96 in, peak 143 in; east and west wall 22 ft 5 in each, the south end
  three walls of about 7 ft (taped). Floor 367 sq ft, air 3,614 cu ft (calculated).
- The north wall is not glazed. Concrete floor, wooden frame (notes).
- Shell since December 2023: 6 mm opal twin-wall polycarbonate (notes), about 800 sq ft (calculated). It scatters the
  light and lets through 50 to 57% of it and 66% of the sun's heat (maker).
- The controller can let in outdoor air through one vent only, 24 x 24 in (notes), too small for the two fans. On hot
  days more air can be let in by hand (notes).
- Strong sun brings in about 87,000 BTU an hour. With the house 10 F warmer than outdoors, the fans carry out 34,000 to
  39,000 of them (calculated). On hot days evaporating water does the rest.
- The house loses 0.233 kW, about 800 BTU an hour, for each F above outdoors. Without heat, two thirds of the difference
  are gone after 5.6 hours (measured, 60 days from September 15, 2026).
- By day the house was 13 F warmer than outdoors at 65 F, 2 F warmer at 80 F, 6 F cooler at 90 F and 14 F cooler at
  100 F (measured, medians, March to September 2026). This takes fogger and mist. On September 4 the mist had reached
  its daily limit, and a fault, corrected since, stopped the fogger. At 94 F outdoors the house then rose to 100.6 F,
  its highest reading, with the vent open and both fans on.

## Zones

Averages (measured) of temperature and drying power (VPD). Summer: noon to 6 PM, June and July 2026. Winter: day and
night, November 19 to December 21, 2026.

| Wall | Summer | Winter | What is there |
|---|---|---|---|
| North | 87.2 F, 2.11 kPa | 64.6 F, 0.78 kPa | Vent, furnace, controller, valves. No plants |
| East | 83.4 F, 1.33 kPa | 66.9 F, 0.95 kPa | Hydroponic rack, shelves. No mist line. Shade from a tree in the morning |
| West | Until July 10, with its mist: 80.1 F, 0.67 kPa. After, without: 84.6 F, 1.30 kPa | 65.8 F, 0.73 kPa | Shelves, wall drip |
| South | 81.5 F, 0.87 kPa | 72.9 F, 1.39 kPa | Both fans, wall drip. The furnace blows warm air at the probe |
| Outdoors | 85.4 F (82.8 F until July 10, 89.8 F after) | 38.8 F | |

The orchids, the fogger and the center mist hang in the center, which has no probe.

## Owner-confirmed crops and feeding

The owner, December 22 and 23, 2026 ([#2162](https://github.com/jvallery/verdify-platform/issues/2162)):

- **South and west walls: potted canna lilies**, outdoors in summer, here for the winter. On December 23 he wrote that
  nothing worth monitoring is planted at the west wall yet, so it is open whether any stand there. One valve waters all
  wall pots for the same minutes. He has checked every drip outlet: the present flow is the normal one (38 gallons in
  ten minutes, measured).
- **Center: Vanda orchids**, fed by hand once a week with a sprayer. Do not propose another feed on top. The wall
  fertilizer does not reach them.
- **Hydroponic channels (east rack): mostly lettuce and peppers** (owner, December 29, 2026). Not known: how many, which
  varieties, their stage and the fertilizer in the tank. The separate seedlings on the east rack are not identified. Both
  crops share one tank, so the lettuce, which wants the weaker feed, sets the target after a water change: pH 5.8 to 6.2
  and EC about 1,350 uS/cm, at most 1,400. The alert's range, pH 5.5 to 6.5 and EC 800 to 2,000, fits the mix: our
  recipes ask for 1,000 to 1,400 for lettuce and 1,750 for growing peppers. Fruiting peppers want 2,250, too strong for
  the lettuce: give them a tank of their own rather than a wider range.
- **Summer 2026** was not a good time, and all is well again. The plants on the south wall changed during it. From
  June 10 to November 5 the south soil probe stood in another plant's pot (crop register).

| | Water, as set on December 23, 2026 | Food |
|---|---|---|
| Wall pots | 10 minutes from 10:19 AM (100 minutes before solar noon) on Monday, Wednesday, Friday and Sunday. The wall pots come first, because the orchids' mist keeps the water line from its first burst to its last, pauses included | **FoxFarm Grow Big 6-4-4**, liquid: 2 to 3 teaspoons a gallon at every other watering (maker). Off now |
| Orchids | 60 bursts of 20 seconds, 4 minutes apart, every day from 10:59 AM (an hour before solar noon) to 3:15 PM. The mist ends in the afternoon, so that roots and air can dry before the night | **Orchid Love** by GS Plant Foods, liquid, kelp and fish: 1 to 2 fl oz a gallon (seller) |

- **The wall fertilizer** goes through an **EZ-FLO 2020-HB** injector with a 2-gallon tank, "relatively full" on December
  22. How much of that is concentrate, the injector's setting and its true ratio are unknown: do not calculate a dose. It
  stays off until somebody has watched a run: in 45 feeds of May 2026 the water meter showed practically no flow.
- **In spring and summer** the start times move with the sun. The plan for the wall pots, not proven yet (#2162): water
  on up to seven days a week when a soil probe that feels the drip asks for it, and fertilizer once a week, only while
  the plants grow. The planned dose, 50 to 100 mg of nitrogen in a liter, is low on purpose: the maker's gives 160 to
  230 mg or more (calculated).
- **Nobody has measured or counted** how much water each pot gets, how many canna lilies and orchids there are, whether
  the canna lilies grow or rest, and how much light reaches the orchids.

The orchids in the register came from Fantasy Orchids in Louisville, Colorado, in the spring of 2026 (lab site). About
20 young plants of an unknown kind stood in the rack on December 22, 2026 (camera).

## Equipment

[CONTROL-ARCHITECTURE.md](../CONTROL-ARCHITECTURE.md), section 5, has the rules that switch the climate machines. The
measured watts are from October 21 to December 23, 2026
([#2205](https://github.com/jvallery/verdify-platform/issues/2205)).

| Machine | What it is and does |
|---|---|
| Controller | KinCony KC868-E16P: an ESP32 with 16 relays. Spare and wires: [The controller is dead](../runbooks/controller-is-dead.md) |
| Heater 1, electric. It goes first, because it does not depend on gas (owner, November 5, 2026) | 1,500 W (label), 1,434 W (measured). Alone it holds the house about 6 F above outdoors (calculated) and warms it by 1.65 F an hour (measured, autumn 2026). It has a hand switch of its own (notes) |
| Heater 2, gas furnace, the backup | Lennox LF24-75A-5: burns 75,000 BTU an hour, gives 60,000 at sea level (maker), less here (not measured). It warms the house by 19.4 F an hour (measured, autumn 2026) |
| Fan 1 (southwest), fan 2 (southeast) | Ken Brown, 18 in: 2,450 cubic feet a minute each (maker), 94 W each (measured) |
| Vent (north) | Motor, 24 W while the vent is open (measured), insect screen (notes). Nothing reports its position |
| Fogger (center) | Jaybird AquaFog Turbo XE 2000: 771 W (measured). Made for 4 to 34 gallons an hour, with drops of 5 to 10 microns at low, 25 at middle and 35 at high output (maker) |
| Main lamps | 15 Barrina T8 tubes, 4 ft, 42 W: 630 W (notes) |
| Shelf lamps | 34 Barrina T8 tubes, 2 ft, 24 W: 816 W. 14 at the rack, 5 east, 15 west (notes) |

- **The fogger gets 52 gallons an hour** (0.87 a minute). A two-minute run with the vent shut passes 1.7 gallons, and a
  minute later the air of the house holds only about 0.08 more, 2.9 g in each cubic meter (measured, December 2 to 23,
  2026). The owner can turn the flow down. Our target is a third of it, at most 18 gallons an hour (#2205). This is not
  done yet.
- **The lamps** go on below 40,000 lux and off from 48,000, the main lamps from 7 AM to 8 PM and the shelf lamps from
  7 AM to 10 PM (settings of December 23, 2026). The limits are the light on the roof. Since the second
  controller update the new meter in the house decides, where they are 175 and 210 umol/m2/s: see Light Meters.

## Water System

- In use: the wall drip (L01), the fogger (L11) and the center mist (L04), which has 25 nozzles (notes) and passes 1.6
  gallons a minute (measured). The pipes of the center drip (L05, L06) are not connected (notes).
- Fogger and mist may use 300 gallons a day together, and more only while the VPD is above 2.5 kPa or the house is at
  100 F. The center mist runs at most 120 minutes a day (settings of December 23, 2026). On hot days 300 gallons are not
  much: from July 15 to October 1, 2026 the meter counted that or more on 25 of the 39 days that reached 90 F.
- The mist on the south and west walls (L07 to L10), with 30 and 15 nozzles (notes), has been off since July 10, 2026.
- The mist water runs through a gas heater, Rinnai RE140iN, set to 86 F or to 68 F: the notes say both.
- The rack has 60 places (notes), its own pump and a tank that is filled and fed by hand. The controller has no part in
  it.

## Sensors

- **Air:** six Tzone probes: four walls, the controller's case, the vent. The south wall had none from August 2 to
  November 14, 2026. The one at the vent read 12 F too warm (median) from 3 to 7 PM in June 2026.
- **Soil:** a DFRobot SEN0604 in a south and in a west pot, since November 25, 2026. The west one always reads exactly
  100% and waits for a plant (owner). The south one did not feel the drip: 39.0% before the run of December 23, at most
  39.3% in the four hours after it. Do not set the watering by it until somebody has seen a drip outlet in its pot
  (#2162).
- **Light:** two meters. The new one (DFRobot SEN0641, since November 24, 2026) counts the light that plants use. It
  hangs in full sun (owner), but shadows cross it before and after noon (measured). Compared with the light on the roof
  on December 23, it needs no correction, but it can be off by about 15%. The lamps go by it since
  the second controller update. The older one gives lux and decides nothing.
- **Water:** the meter (DAE AS200U-75P) gives one pulse a gallon and counts all water, the sink and a hose included. Its
  scale was never checked.
- **Not measured:** carbon dioxide (no value of its probe could be used), the level in the rack's tank, gas, the lamps'
  electricity.

## Protection Limits

- At or above 100 F: vent open, both fans, both heaters off.
- At or below 40 F: vent closed, fans off, both heaters on, fog and misters off.

## Light Meters

- **The lamps go by the PAR meter** since the second controller update (owner, December 23). Its average over about half
  an hour counts, because shadows cross it. 40,000 lux on the roof are 175 umol/m2/s there. From November 25 to December 23,
  2026 the lamps would have rested as long by it as they did by the roof station, about two hours a day, and the sun
  would have switched them 2.6 times a day instead of 7.4 (calculated).
- **When a meter fails:** if the PAR meter is silent for five minutes, the lamps go by the roof station. If that is
  silent for ten minutes too, they stay on through their hours. After dark, while lamps are still on, the controller also
  looks whether they shine on the PAR meter: above 12 umol/m2/s, the lamps go by the roof station until a later night
  shows less. From April 7 to September 4 it cannot see the main lamps: with the hours of December 23, 2026 they are off
  before it looks.
- **PAR meter** (DFRobot SEN0641, first reading November 24, 2026, `climate.ppfd_umol_m2_s`): it counts the light that
  plants use, and it alone makes the daily light sum. The comparison with the light on the roof (roof lux x 0.0185) gives
  no reason for a correction factor, but it cannot exclude an error of about 15%. On the clear days from December 7 to
  16, 2026, between 9:45 and 14:15 MST, its best 15 minutes show 0.41 to 0.47 of the light on the roof, and by the
  maker's sheets the glazing lets 0.50 to 0.57 through. Before and after these hours shadows fall on the roof station
  itself, so the share can be much higher and says nothing about the meter. Over the whole of these days the meter got
  0.28 to 0.30, because shadows cross it. From November 25 to December 1 it got only about 0.21, and from December 2 to
  6 only 0.10 to 0.16. Why the share rose on December 7 is not known, so do not compare the days before it with the days
  after. After dark all lamps together add only about 1 umol/m2/s there.
- **Older light meter** (analog, `climate.lux`), which decides nothing: lux = volts at the pin x 5/3.3 x 65,535/5. A
  reading of 0 means 2,820 lx or less, because its input cannot show less. It can be off by about 1,200 lx plus 20%.
  Stored values above 0 are 2,820 lx too low from 2026-03-16 00:30 UTC until 2026-12-30 18:06 UTC, when the controller
  restarted on firmware `2026.12.29.0148.d444b271`, the first that reports `gl_light_source`. Before March 16 the lowest
  value is 2,820 instead of 0. Since December 30 no value lies between 0 and 2,820.

## Utility Rates

As our cost figures use them:

- Electric: $0.111/kWh
- Gas: $0.83/therm (100,000 BTU)
- Water: $0.00484/gal
- Heat from gas costs about a third of heat from electricity (calculated, furnace at 80%).

## Key Physics

- With the vent open and the fans on, fog cools, but the dry outdoor air carries the moisture away. With the vent shut
  the air gets humid, and the heat stays in.
- Dry air cools well: water can cool outdoor air of 90 F and 15% humidity by 31 F here (calculated).
- The forecast of the sun is poor: from December 9 to 21, 2026 the measured sun was 63 to 87% of the evening forecast.
  The mean temperature was within 5 F of it on twelve of the thirteen days.
- The forecast of the night is too cold: over 59 nights from October 24 to December 22, 2026 the low forecast 6 to 24 hours
  ahead was 2 F below the measured low on average. It missed by 2.7 F on average, by up to 14.5 F on the cold side and
  4.5 F on the warm side. Use the forecast low as it is: adjusted for the error of the last 30 days, it missed 3 nights
  at or below 20 F instead of 1 (24 nights from November 29).
