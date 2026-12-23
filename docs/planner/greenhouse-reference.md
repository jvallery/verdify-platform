# Greenhouse Operational Reference

What stands, runs and grows in the greenhouse on December 23, 2026. In brackets, how each number is known: **measured**
(own probes and meters), **taped** (April 2026), **maker** (label or data sheet), **notes** (the owner's, spring of
2026), **owner** (his word) or **calculated**. "House" is the average of the wall probes. The band, the schedules and
the crop register change: read them from the live system.

## Physical

- Longmont, Colorado, 5,090 ft. The air is 17% thinner than at sea level, so fans and burner do less than their labels
  say.
- A long hexagon: 339 in long, 164 in wide, walls 96 in, peak 143 in; east and west wall 22 ft 5 in each, the south end
  three walls of about 7 ft (taped). Floor 367 sq ft, air 3,614 cu ft (calculated).
- The north wall is the wall of a house, without glazing. Concrete floor, wooden frame (notes).
- Shell since December 2023: 6 mm opal twin-wall polycarbonate, about 800 sq ft (calculated). It scatters the light and
  lets through 50 to 57% of it and 66% of the sun's heat (maker).
- All outdoor air enters through one vent of 24 x 24 in, too small for the two fans. Strong sun brings in about 87,000
  BTU an hour, and the fans carry out 34,000 to 39,000 (calculated).
- The house loses 0.233 kW, about 800 BTU an hour, for each F above outdoors. Without heat, two thirds of the difference
  are gone after 5.6 hours (measured, 60 days from September 15, 2026).
- By day the house was 13 F warmer than outdoors at 65 F, 2 F warmer at 80 F, 6 F cooler at 90 F and 14 F cooler at
  100 F (measured, medians, March to September 2026). Its highest reading was 100.6 F, on September 4.

## Zones

Averages (measured) of temperature and drying power (VPD). Summer: noon to 6 PM, June and July 2026. Winter: day and
night, November 19 to December 21, 2026.

| Wall | Summer | Winter | What is there |
|---|---|---|---|
| North | 87.2 F, 2.11 kPa | 64.6 F, 0.78 kPa | Vent, furnace, controller, valves. No plants |
| East | 83.4 F, 1.33 kPa | 66.9 F, 0.95 kPa | Hydroponic rack, shelves. No mist line. Shade from a tree in the morning |
| West | 81.8 F, 0.91 kPa | 65.8 F, 0.73 kPa | Shelves, wall drip |
| South | 81.5 F, 0.87 kPa | 72.9 F, 1.39 kPa | Both fans, wall drip. The furnace blows warm air at the probe |
| Outdoors | 85.4 F | 38.8 F | |

The orchids, the fogger and the center mist hang in the center, which has no probe.

## Owner-confirmed crops and feeding

The owner, December 22 and 23, 2026 ([#2162](https://github.com/jvallery/verdify-platform/issues/2162)):

- **South and west walls: potted canna lilies**, outdoors in summer, here for the winter. One valve waters all wall pots
  for the same minutes. He has checked every drip outlet: the present flow is the normal one (38 gallons in ten minutes,
  measured).
- **Center: Vanda orchids**, fed by hand once a week with a sprayer. Do not propose another feed on top. The wall
  fertilizer does not reach them.
- **Summer 2026:** the plants on the south wall changed. He calls that time "not a great spot", and good again now. From
  June 10 to November 5 the south soil probe stood in another plant's pot (crop register).

| | Water, as set on December 23, 2026 | Food |
|---|---|---|
| Wall pots | 10 minutes from 10:19 AM (100 minutes before solar noon) on Monday, Wednesday, Friday and Sunday. This is before the mist: the pressure is enough for one line at a time (notes), and a program holds the line until its last pause is over | **FoxFarm Grow Big 6-4-4**, liquid: 2 to 3 teaspoons a gallon at every other watering (maker). Off now |
| Orchids | 60 bursts of 20 seconds, 4 minutes apart, every day from 10:59 AM (an hour before solar noon) to 3:15 PM. This ends before the evening, when the air is humid anyway | **Orchid Love** by GS Plant Foods, liquid, kelp and fish: 1 to 2 fl oz a gallon (seller) |

- **The wall fertilizer** goes through an **EZ-FLO 2020-HB** injector with a 2-gallon tank, "relatively full" on December
  22. How much of that is concentrate, the injector's setting and its true ratio are unknown: do not calculate a dose. It
  stays off until somebody has watched a run: in 45 feeds of May 2026 the water meter showed practically no flow.
- **In spring and summer** the start times move with the sun. The plan for the wall pots, not proven yet: water on up to
  seven days a week when the south soil probe asks for it, and fertilizer once a week, 50 to 100 mg of nitrogen in a
  liter, only while the plants grow.
- **Nobody has measured or counted** how much water each pot gets, how many canna lilies and orchids there are, whether
  the canna lilies grow or rest, whether any stands at the west wall, and how much light reaches the orchids.

The orchids in the register came from Fantasy Orchids in Louisville, Colorado, in the spring of 2026 (lab site). About 20
young plants of an unknown kind stood in the rack on December 22, 2026 (camera).

## Equipment

[CONTROL-ARCHITECTURE.md](../CONTROL-ARCHITECTURE.md), section 5, has the rules that switch the climate machines.

| Machine | What it is and does |
|---|---|
| Controller | KinCony KC868-E16P: an ESP32 with 16 relays. Spare and wires: [The controller is dead](../runbooks/controller-is-dead.md) |
| Heater 1, electric. It goes first, because it does not depend on gas (owner, November 5, 2026) | 1,500 W (label), 1.45 kW (measured). Alone it holds the house about 6 F above outdoors (calculated) and warms it by 1.65 F an hour (measured, autumn 2026). It has a hand switch of its own |
| Heater 2, gas furnace, the backup | Lennox LF24-75A-5: burns 75,000 BTU an hour, gives 60,000 at sea level (maker), less here (not measured). It warms the house by 19.4 F an hour (measured, autumn 2026) |
| Fan 1 (southwest), fan 2 (southeast) | Ken Brown, 18 in: 2,450 cubic feet a minute each (maker), 107 W each (measured, December 2026) |
| Vent (north) | Motor, insect screen. Nothing reports its position |
| Fogger (center) | Jaybird AquaFog Turbo XE 2000: 775 W (measured, autumn 2026). Made for 4 to 34 gallons an hour, with drops of 5 to 10 microns at low, 25 at middle and 35 at high output (maker) |
| Main lamps | 15 Barrina T8 tubes, 4 ft, 42 W: 630 W (notes) |
| Shelf lamps | 34 Barrina T8 tubes, 2 ft, 24 W: 816 W (notes). 14 at the rack, 5 east, 15 west |

- **The fogger gets 52 gallons an hour** (0.87 a minute, measured), and the owner will turn it down to about 15. A
  two-minute run with the vent shut passes 1.7 gallons; a minute later the air of the house holds only about 0.07 more,
  2.5 g in each cubic meter (measured, December 2 to 23, 2026).
- **The lamps** go on below 40,000 lux outdoors and off above 48,000, the main lamps from 7 AM to 8 PM and the shelf
  lamps from 7 AM to 10 PM (settings of December 23, 2026).

## Water System

- In use: the wall drip (L01), the center mist (L04: 25 nozzles, 1.6 gallons a minute, measured) and the fogger (L11).
  The pipes of the center drip (L05, L06) are not connected (notes).
- The mist on the south and west walls (L07 to L10, 30 and 15 nozzles) has been off since July 10, 2026. One pulse of it
  lowered the VPD by 0.15 kPa in the south and 0.13 in the west, one of the center mist by 0.04 (measured, March 25,
  2026).
- The mist water runs through a gas heater, Rinnai RE140iN, set to 86 F or to 68 F: the notes say both.
- The rack has 60 places, its own pump and a tank that is filled and fed by hand. The controller has no part in it.

## Sensors

- **Air:** six Tzone probes: four walls, the controller's case, the vent. The south wall had none from August 2 to
  November 14, 2026. The one at the vent read 12 F too warm (median) from 3 to 7 PM in June 2026.
- **Soil:** a DFRobot SEN0604 in a south and in a west pot, since November 25, 2026. The west one always reads exactly
  100%; the owner leaves it until something is planted there. The south one read 39% before the drip run of December 23
  and three hours after it.
- **Light:** the meter (DFRobot SEN0641) is new since November 24, 2026 and hangs in full sun. Its readings are being
  calibrated.
- **Water:** the meter (DAE AS200U-75P) gives one pulse a gallon and counts all water, the sink and a hose included. Its
  scale was never checked.
- **Not usable:** carbon dioxide. **Not measured:** the level in the rack's tank, gas, the lamps' electricity.

## Protection Limits

- At or above 100 F: vent open, both fans, both heaters off.
- At or below 40 F: vent closed, fans off, both heaters on, fog and misters off.

## Utility Rates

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
