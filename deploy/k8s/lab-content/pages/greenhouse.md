---
title: The greenhouse
description: What the building is, what is in it, and why strong sun, thin walls and one small air inlet make it hard to hold.
aliases:
  - greenhouse/equipment
  - greenhouse/structure
  - greenhouse/zones/center
  - greenhouse/zones/east
  - greenhouse/zones
  - greenhouse/zones/north
  - greenhouse/zones/south
  - greenhouse/zones/west
---

Verdify is one real greenhouse in Longmont, Colorado, built against the wall of a house. It is small and light, loses heat fast, and in strong sun it takes in more heat than its fans can carry away. Each of its four walls has a climate of its own. That makes it harder to steer than its size suggests.

## The shell

The greenhouse is a long hexagon, about 28 feet long and 14 feet wide, 8 feet high at the walls and 12 feet at the peak. That makes 367 square feet of floor and 3,614 cubic feet of air.

The shell is milky polycarbonate, two thin sheets with air between them, 6 millimeters in all. It has been in place since December 2023 and scatters the sunlight. Its area is about 800 square feet, a little more than twice the floor, and heat leaves through all of it. The north wall is shared with the house. A tree shades the east side in the morning.

<figure class="media-figure"><a href="/static/photos/interior-south-zone.jpg"><img src="/static/photos/interior-south-zone.jpg" alt="The south end from inside, with two round fans in the walls, mist nozzles on pipes, yellow canna lilies in pots and small orchids on wire shelves." loading="lazy"></a><figcaption>The south end in May 2025: two exhaust fans, mist nozzles, canna lilies in flower, orchids on the shelves.</figcaption></figure>

## Why it is hard to hold

**Too much sun.** Strong sun brings in about 87,000 BTU an hour. The fans can really carry out 34,000 to 39,000, less than half. Both numbers are calculated, not measured. Fog and mist help, because water takes up heat when it evaporates.

**Too little air.** Each of the two fans is built to move 2,450 cubic feet a minute. All the outside air for both comes through one opening of 24 by 24 inches, and that is too small.

**A thin shell.** For each degree F that the greenhouse is warmer than outdoors it loses about 800 BTU an hour. With 20 F outside and 64 F inside that makes 35,000 BTU an hour, seven times what the electric heater can give. If all heat failed, two thirds of that difference would be gone after six hours.

**Thin air.** The greenhouse stands at 5,090 feet, where the air is about 17% thinner than at sea level. So the fans and the gas burner do less than their labels say.

No software removes these limits. A larger air inlet and shade on the outside would ease the first two.

## Four walls, four climates

A probe on each wall measures temperature and humidity. The table shows how much of the time each wall was inside the band, the range of temperature and [drying power](/climate#drying-power) that the owner sets, and on which side it was outside.

<!-- block: walls -->

In winter the south wall is warm and dry, and the other three are cool and damp. From November 19 to December 21, 2026 the south wall had 72.9 F on average and the north wall 64.6 F, with 38.8 F outdoors. Part of that gap comes from the place of the south probe, which hangs in the warm air of the furnace.

In summer it is the other way around. On the afternoons of June and July 2026 the north wall was the hottest and driest, with 87.2 F on average, because the hot outside air comes in there. Fog and mist cooled that air on its way to the fans in the south, and the south wall had 81.5 F, almost 4 F less than outdoors.

The chart shows the last three days at three of the walls. Look at the line of the south wall: it jumps with every burn of the furnace.

<iframe class="home-panel-card__iframe" title="Temperature at the south, east and west walls, last 3 days" src="https://graphs.verdify.ai/d-solo/site-climate/?orgId=1&panelId=11&theme=light&from=now-72h&to=now" width="100%" height="460" frameborder="0" loading="lazy"></iframe>

The north wall is missing in this chart. One number for the whole greenhouse hides such differences, and [what works and what does not](/record) shows how much.

## What is in it

| Equipment | What it does | In numbers |
|---|---|---|
| Electric heater | Heats first | 1.45 kilowatts |
| Gas furnace | Helps when the electric heater is not enough | 75,000 BTU an hour by its label |
| Vent and two fans | Outside air comes in at the north wall, the fans push it out in the south | 2,450 cubic feet a minute for each fan, by the label |
| Fogger | Fills the air with very fine drops, from the center | 775 watts |
| Mist | Wets the bare roots of the orchids in the center | 25 nozzles on 5 heads |
| Drip line | Waters the pots along the south and west walls | 26 to 39 gallons in a run of 10 minutes, in November 2026 |
| Lamps | Two circuits: the main lamps, and the lamps over the shelves | 630 and 816 watts by their labels |
| Hydroponic rack | Grows plants without soil at the east wall, in two rows of channels with one tank | 60 places |

Two more mist lines, on the south and west walls, were switched off on July 10, 2026.

If you want to build something like this, here are the makes. The controller is a KinCony KC868-E16P, a board with an ESP32 chip and 16 relays. The furnace is a Lennox LF24-75A-5, the fogger a Jaybird AquaFog Turbo XE 2000, and the lamps are Barrina T8 tubes. The climate probes are from Tzone, and the soil probes and the light meter from DFRobot.

<figure class="media-figure"><a href="/static/photos/north-wall-service-core.jpg"><img src="/static/photos/north-wall-service-core.jpg" alt="The north wall, with a corner of the furnace, a square vent with slats, a row of black water valves on copper pipes and a steel sink." loading="lazy"></a><figcaption>The north wall: furnace, the only air inlet, and the row of water valves. Undated.</figcaption></figure>

## What is measured

Once a minute the database stores the temperature and humidity at each wall, the carbon dioxide in the air, the weather outside, the moisture in two pots and the light at one place. The pH, salt level and temperature in the tank of the rack come every five minutes. A water meter counts whole gallons, an electricity meter covers the heater, the fans, the vent and the fogger, but not the lamps, and two cameras take pictures.

On December 22, 2026 two of these sensors could not be trusted: the one for carbon dioxide and the probe in the pot at the west wall. [The data page](/data) says why, and lists every gap and wrong value that we know of.
