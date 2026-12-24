---
title: Water
description: Who gets water in the greenhouse, whether it arrived, what is in the tank, and how the wall pots went five weeks without automatic water.
aliases:
  - greenhouse/hydroponics
  - hydro
  - greenhouse/irrigation
  - irrigation
  - climate/irrigation
  - greenhouse/fertigation
  - water/irrigation
  - greenhouse/soil
  - climate/water
---

The pots along the walls, the orchids and the fogger share one water line. The controller runs only one watering program at a time, and that is how the wall pots went five weeks without automatic water in November and December 2026. Of all the faults in our [audit of December 22, 2026](https://github.com/jvallery/verdify-platform/blob/main/docs/reviews/platform-audit-2026-12-22.md) it was the worst for the plants.

## Who gets water, and when

The controller starts each program by its own clock, counted from sunrise or from solar noon, when the sun is highest. A program keeps the line from its first burst to its last, pauses included.

<!-- block: watering -->

The table counts valves, not water. Only the water meter can tell whether any arrived. It counts everything that passes, the sink and a hose included.

## Five weeks without water

After November 17, 2026 the wall pots got no automatic water until December 23. In the 36 days up to November 17 the orchids had got less than 9 minutes of mist in all, and on the next day a new program for them began: 60 bursts a day with pauses of 8 minutes. The bursts take only 20 minutes in all, but with the pauses the program held the line for 8 hours and 12 minutes. The run for the wall pots was due inside that time. It waited an hour and gave up, 20 times until December 21. The fertilizer run for the same pots, due on the other days, was missed 15 times in the same way.

It was no secret. The dashboard showed every missed run, and 28 of the 34 daily reviews that [the AI](/ai) wrote for November 18 to December 21, 2026 named them. But nobody got a message, and no review found the cause.

On December 22, 2026 the wall run got a new time, 40 minutes before the mist. The program editor checks each change against a whole year and warns when two programs can meet. Two missed runs in a row raise an urgent alert, and it ends only after a later run with water at the meter. The first run at the new time brought 38 gallons on December 23, 2026. On that day the pauses of the mist were also halved, to 4 minutes, so that it ends in the afternoon.

Pots can also stay dry while every run counts as done, because a valve that opens is not water that arrives. On February 17, 2026 the valve for the wall pots stayed open for more than 13 hours instead of 10 minutes, and about 985 gallons ran through before the flow stopped in the afternoon. In the next 19 days the valve opened every morning, but less than 50 gallons in all passed the meter for the whole greenhouse. One normal run took about 25. No record says why the valve stayed open or why the water then stayed away, and the list of alerts begins only on March 23, 2026. On December 22, 2026 there was still no alert for a valve that opens without water. Since the next day the alert treats a run of the wall pots that brings hardly any water like a missed one.

## The soil

One pot at the south wall and one at the west wall have a probe for soil moisture. Look at the south line: it falls as long as no water comes.

<iframe class="home-panel-card__iframe" title="Soil moisture at the south wall, last 30 days" src="https://graphs.verdify.ai/d-solo/site-irrigation/?orgId=1&panelId=10&theme=light&from=now-30d&to=now" width="100%" height="460" frameborder="0" loading="lazy"></iframe>

From November 25, 2026 the probe at the west wall stood at exactly 100%, which cannot be right. As long as it does, nobody knows how wet the west pots are, and the chart leaves it out.

The south pot fell from 61% on November 26 to 40% on December 22, 2026. An alarm for dry soil rings at 20%. It would have stayed silent, though: it rang only for a wall with plants in the register, and the canna lilies were entered there only on December 22.

On December 22, 2026 the plan had four runs a week, and the probe at the south wall hinted that this was too many. Without water the pot loses about 6 percentage points of soil moisture a week, and by our estimate one run of 10 minutes should give back 7 to 9. The run of December 23 gave back nothing: the probe read 39.0% before it and at most 39.3% in the next four hours. Either that pot gets no water from the drip, or the water runs past the probe. In the same month the owner decided that measurements will set the days, not habit. For that, a probe has to feel the water, and on December 23, 2026 none did.

## The tank

The [hydroponic rack](/plants) has a tank of its own. The salt level tells how much plant food is dissolved in the water. It is measured in µS/cm: the more salt, the better the water carries electricity.

<!-- block: tank-soil -->

Sour water is a pattern here, not an accident. Five times between January and December 22, 2026 the pH fell from about 6 to between 4.0 and 4.8 within three weeks, mostly after a refill. By December 22, 2026 the tank had been out of range for almost four weeks, and nobody had been told, because there was no alert for it. The record had failed here, too. From April 18 to November 1, 2026 the values of the tank sensor were stored in the wrong columns of the database, so the salt level read 2,478 almost the whole time, and nobody noticed. Most of the pattern above comes from those values, put back in order.

Since December 23, 2026 an alert watches the tank as long as the register lists plants in the rack. When the pH or the salt level has been out of range for 24 hours, the dashboard shows a warning, and at values that harm the plants the owner's phone rings too. It rang on the first morning.

## Fertilizer

The orchids get theirs by hand. The tank of the rack is filled and fed by hand too, and nothing measures how full it is. For the wall pots there is an injector that mixes liquid fertilizer into the water, but up to December 22, 2026 nobody had seen it work. In May 2026 it ran 45 times, for the walls and the center, and after the first two minutes of a run the water meter never counted a gallon. The rinse with plain water that followed did pass, so the meter was fine. The controller judges a run by its valve and not by the meter, so nothing looked wrong. On December 22, 2026 its program was switched off until a person has stood beside it and seen it work.

## How much

<!-- block: months-water -->

On December 23, 2026 the gallons from January to April 2026 were not exact. Until March two counters had written into one column, and the program that adds up the gallons had mixed them. Counted again from the single readings, January had about 920 gallons, February about 1,525 and March about 2,400. In April the counter fell back to zero 133 times, and the first gallons after each time were not counted, about 165 in all. From May to November the same cost about 130 gallons, less than half a percent.

On four days in May 2026 the counter also jumped by 27 to 162 gallons within a minute, 415 in all. The table leaves these jumps out, because the line can hardly carry that much.

In summer the water is mostly for cooling: from May to September 2026 fog and mist took more than nine tenths of it. From December 1 to 21, 2026 half went through the fogger, and almost all the rest was mist for the orchids.

Up to December 23, 2026 the fogger took too much water. When it ran alone, from November 18 to December 21, 2026, the meter counted 0.87 gallons a minute, or 52 an hour. The maker builds this machine for 4 to 34 gallons an hour, and with less water its drops are finer. In 25 runs with the vent closed, from December 2 to 22, 2026, only about a twentieth of the water was in the air afterwards. The rest probably ended on the floor. On December 23, 2026 the next step was to turn the water down to about a third.

We found no hidden leak: in the 35 nights before our audit of December 22, 2026 the meter counted one gallon while every valve was closed.

The chart shows the flow of the last seven days against the sun. When the wall pots get water, a tall peak stands in the morning. The other waves are fog and orchid mist: low in winter, high on hot days.

<iframe class="home-panel-card__iframe" title="Water flow against the sun, last 7 days" src="https://graphs.verdify.ai/d-solo/site-home/?orgId=1&panelId=128&theme=light&from=now-7d&to=now" width="100%" height="460" frameborder="0" loading="lazy"></iframe>

The flow is averaged over 30 minutes, so a short burst looks smaller than it was. The chart does not say which machine took the water.
