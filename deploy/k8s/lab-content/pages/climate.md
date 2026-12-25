---
title: How the controller keeps the climate
description: Nine fixed rules, checked once a second by a small computer in the greenhouse, try to keep the climate inside a band the owner sets.
aliases:
  - start/climate
  - climate/controller
  - climate/cooling
  - climate/heating
  - climate/humidity
  - greenhouse/operations
  - greenhouse/how-the-greenhouse-operates
  - greenhouse/how-it-works
  - data/forecast
  - forecast
  - reference/ai-tunables
  - reference/planner-contract
  - reference/safety
  - intelligence/safety-architecture
---

A small computer on the wall of the greenhouse decides the climate by itself. Once a second it compares the air with a range that the owner has set, and it switches heaters, vent, fans, fogger and mist by nine fixed rules. It has worked this way since the afternoon of November 16, 2026. No AI, no weather forecast and no server takes part in these decisions.

<figure class="media-figure"><a href="/static/photos/kincony-relay-closeup.jpg"><img src="/static/photos/kincony-relay-closeup.jpg" alt="An open white box with a green circuit board, a column of clear relays, a power supply and many colored wires." loading="lazy"></a><figcaption>The controller's relay board, April 2026. Each relay switches one machine or valve.</figcaption></figure>

## The band

The band is the range in which the greenhouse should stay. It has four lines: the lowest and the highest temperature, which we call the low line and the high line, and the lowest and the highest drying power of the air, the low and the high drying line. The owner sets each line for four moments: sunrise, solar noon (when the sun is highest), sunset and solar midnight (half a day after solar noon). That makes 16 values. The controller draws a smooth curve through them, so the band follows the sun and the length of the day.

<!-- block: band-values -->

Only the owner, signed in, can change these values. No other software and no AI does. The editor refuses a band narrower than 6.5 F or 0.35 kPa, because in a narrower one heating and cooling, or drying and fogging, could work against each other.

### Drying power

Drying power is how strongly the air pulls water out of the leaves. It is measured in kilopascals (kPa), and growers know it as vapor pressure deficit, or VPD. A low value means humid air, a high value means dry air. We use it instead of relative humidity because the same relative humidity dries a leaf faster in warm air than in cool air.

## Nine rules

| Rule | On | Off | What it does, and why |
|---|---|---|---|
| 1. Electric heater | below the low line + 3.5 F | above the low line + 4.5 F | Goes first, because it does not depend on gas and the property has solar power. |
| 2. Gas furnace | below the low line + 0.5 F | at the low line + 3.0 F | Helps when the electric heater is not enough. |
| 3. Vent and first fan | above the high line | 2.0 F below the high line | Carry the heat out. |
| 4. Second fan | above the high line + 1.5 F | below the high line | Helps when one fan is not enough. |
| 5. Fogger | above the high drying line | 0.15 kPa below the high drying line | Makes dry air more humid. |
| 6. Mist | above the high drying line + 0.30 kPa | below the high drying line + 0.05 kPa | Helps when the fogger is not enough. |
| 7. Drying with outdoor air | below the low drying line + 0.05 kPa | above the low drying line + 0.20 kPa | Vent and first fan swap humid air for drier air from outside. |
| 8. Too hot | at 100 F | below 100 F | Vent open, both fans on, both heaters off, whatever the band says. |
| 9. Too cold | at 40 F | above 40 F | Both heaters on, vent shut, fans, fog and mist off, whatever the band says. |

Fog and mist wait while the greenhouse is below its low line. Since the controller update of December 2026 they also wait while it dries with outdoor air, and for ten minutes after that, unless it has to be cooled. The daily mist for the orchids is not held back by this. And fog and mist wait while the air is less than 8 F above its dew point, the temperature at which water settles on the leaves.

Drying costs heat, so rule 7 has conditions. The dew point outdoors must be at least 3 F lower than indoors, the greenhouse at least 1.5 F above its low line, the furnace off, and nothing being cooled. The heat lost for each kilogram of water must also stay under a limit that the owner sets. On December 22, 2026 it was 0.7 kWh. When it is too humid and only the cold holds the drying back, the furnace comes on earlier, below the low line + 1.5 F, and warms the greenhouse until the drying can start.

The code is public, and you can read [the rules as the controller runs them](https://github.com/jvallery/verdify-platform/blob/main/firmware/lib/climate_law.h).

## The rules at work

Look at the waves in the green line. In the cold months each one is a run of the furnace. The yellow area is the sun: it shows only when the sun was stronger or weaker, so it has no scale.

<iframe class="home-panel-card__iframe" title="Temperature against the band, last 24 hours" src="https://graphs.verdify.ai/d-solo/site-home/?orgId=1&panelId=30&theme=light&from=now-24h&to=now" width="100%" height="460" frameborder="0" loading="lazy"></iframe>

The second chart shows drying power, VPD in its legend, for the same hours. Low is humid, high is dry. The space below zero only holds the bars of the machines.

<iframe class="home-panel-card__iframe" title="Drying power against the band, last 24 hours" src="https://graphs.verdify.ai/d-solo/site-home/?orgId=1&panelId=31&theme=light&from=now-24h&to=now" width="100%" height="460" frameborder="0" loading="lazy"></iframe>

It does not show why a machine waited, for example for drier air outdoors.

## What holds the machines back

Quick switching wears machines out. Heaters, fans and vent stay on or off for at least 5 minutes, and the fogger for at least 2. Only at 40 F and 100 F do heaters, fans and vent act at once. When no indoor reading is left, those that are no longer wanted stop at once too. The two fans take turns as first fan.

The furnace never runs with the vent open. From November 16 to December 22, 2026 that did not happen for a single minute.

A person can start the fogger or the fans by hand for a limited time. Rules 8 and 9 end such a run.

## What it does not do

The controller makes no plan, uses no forecast, does not learn and does not change its own numbers. We tried a perfect forecast in a simulation: heating, cooling or drying in advance would have saved less than two cents of gas a day. The best use we found, a little less electric heat before and during sunshine, would have saved less than ten cents a day, and most of that needs no forecast. Until November 16, 2026 an AI wrote plans for the controller. We measured [what the AI did](/ai) and took it out.

The rules began on November 16, 2026. By December 22, 2026 the greenhouse had never needed rules 3, 4, 8 and 9, so on that day nobody could say how well they hold it in summer.

## When something breaks

| What fails | What happens |
|---|---|
| The server, the internet or the WiFi | The controller carries on. It keeps the last 24 hours of readings and hands them over later. |
| The controller restarts | It takes the band from its own memory. Until it knows the time, it uses the widest range that the 16 values allow. |
| All four wall probes | It takes the temperature from the sensor in its own case, less 1.6 F. Fog, mist and drying stop. |
| That sensor too | It goes by the outdoor temperature. Without that, it switches all climate machines off. |
| The home automation server | The lamps cannot be switched. They are the only part that needs another computer. |
| The light meter in the greenhouse | The lamps go by the weather station on the roof. Without that too, they stay on through their hours. |
| The controller itself | Nothing heats the greenhouse. There is no thermostat behind it. |

By December 22, 2026 the greenhouse had never frozen, as far as we know: the lowest reading at any wall was 40.1 F. Until the controller update of December 2026 the probes gave no reading below 32 F, so after a freeze the controller would have kept the gas furnace off. Its new software reads them below 32 F too.

When the greenhouse stays below 55 F for 15 minutes, falls below 40 F or rises above 100 F, the owner gets a message on the phone. Since December 23, 2026 another message comes earlier: when the furnace is on and the greenhouse still gets colder. If the gas fails in winter, no rule can hold the band: by our calculation the electric heater alone keeps the greenhouse only about 6 F above outdoors.

## One number for the whole greenhouse

The rules use one temperature and one drying power for the whole greenhouse. Until the controller update of December 2026 that was the average of four probes, one on each wall. It was a weakness, because [each wall has its own climate](/greenhouse). The south probe also hangs in the warm air of the furnace. In more than 500 furnace starts with the vent shut, from November 19 to December 21, 2026, it rose 7.7 F on average within 17 minutes, and the other three rose 2.4 F. It lifted the average by about 1.8 F, so the furnace stopped too early for the other walls. Since then the rules go by the middle value: the highest and the lowest probe are left out, and the mean of the other two counts. [What works and what does not](/record) shows the result, wall by wall.
