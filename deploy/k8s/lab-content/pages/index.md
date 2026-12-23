---
title: A real greenhouse, run in the open
description: A real 367-square-foot greenhouse in Longmont, Colorado, that shows its rules, its readings and its faults.
aliases:
  - start/overview
  - greenhouse/cameras
  - cameras
  - start
---

# A real greenhouse, run in the open

<figure class="media-figure"><a href="/static/photos/exterior-night-snow.jpg"><img src="/static/photos/exterior-night-snow.jpg" alt="The greenhouse on a snowy night, lit from inside, with a large bare tree and a brick wall in front of it." loading="lazy"></a><figcaption>The greenhouse on a snowy night, December 2023.</figcaption></figure>

Verdify is one real greenhouse in Longmont, Colorado: 367 square feet of floor, with orchids hanging in the middle. A small computer on its wall decides the climate once a second, by nine fixed rules and inside limits that the owner sets. Until November 16, 2026 an AI wrote plans for the climate. We measured what they brought and took the AI out of the control; since then it writes a review of each day. The results are mixed. In the cold weeks of November and December 2026 the greenhouse as a whole never fell below 58 F, but its north and west walls were too cold or too damp most of the time, and the pots on the south and west walls got no automatic water for five weeks without a message to anybody. The readings and the program code are public, so you can check what we say.

## How the last days went

<!-- block: band-week -->

The band is what the owner allows at each time of day: one range for the temperature, and one for the drying power of the air, which is how strongly it pulls water out of the leaves. The table describes the greenhouse as a whole, the average of one probe on each of the four walls. A single wall can be much worse, as the line below the table shows.

## What is wrong at the moment

This list writes itself from the readings.

<!-- block: attention -->

## The last 24 hours

The green line is the temperature in the greenhouse, and the pale green area is the band. The gray line is the temperature outdoors, the yellow area the sun. The orange and red bars show when the electric heater and the gas furnace ran, the marks at the top when vent, fans, fog and mist did. On December 23, 2026 a bar was missing or too short when its machine had run for many hours without a pause.

<iframe class="home-panel-card__iframe" title="Temperature against the band, last 24 hours" src="https://graphs.verdify.ai/d-solo/site-home/?orgId=1&panelId=30&theme=light&from=now-24h&to=now" width="100%" height="460" frameborder="0" loading="lazy"></iframe>

The chart does not show the single walls. And the dashed line in the middle is not a target, although the chart calls it one: the controller acts only at the edges of the band.

## Two cameras

The page loads new pictures every 30 seconds.

<div class="media-grid media-grid-2 camera-grid">
<img class="camera-snapshot" data-camera-src="https://api.verdify.ai/api/v1/public/cameras/greenhouse_1/latest.jpg?h=1080" src="https://api.verdify.ai/api/v1/public/cameras/greenhouse_1/latest.jpg?h=1080" alt="Latest picture from greenhouse camera 1" loading="eager">
<img class="camera-snapshot" data-camera-src="https://api.verdify.ai/api/v1/public/cameras/greenhouse_2/latest.jpg?h=1080" src="https://api.verdify.ai/api/v1/public/cameras/greenhouse_2/latest.jpg?h=1080" alt="Latest picture from greenhouse camera 2" loading="eager">
</div>

Read on about [how the nine rules work](/climate) or [what works and what does not](/record), or download [the data](/data) and check us.
