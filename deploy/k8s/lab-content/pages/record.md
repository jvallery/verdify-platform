---
title: What works and what does not
description: How much of the time the greenhouse is inside its band, wall by wall and month by month, and what is broken.
aliases:
  - reference/known-limits
  - intelligence/known-limits
  - intelligence/broken
  - start/evidence
  - evidence
  - dashboards
  - data/operations
  - dashboards/operations
  - evidence/operations
  - data/planning-quality
  - evidence/planning-quality
  - evidence/planner
  - evidence/decision-quality
---

In the 33 days from November 19 to December 21, 2026 the greenhouse as a whole was inside its band 77.9% of the time. The band is the range of temperature and drying power that [the owner sets](/climate). No single wall did as well: the north and west walls were inside it for one fifth of the time, the south wall for two fifths, the east wall for two thirds. In the same weeks the pots on two walls got no automatic water. The [audit of December 22, 2026](https://github.com/jvallery/verdify-platform/blob/main/docs/reviews/platform-audit-2026-12-22.md) puts it in one line: "The platform is dependable; the plants are not yet well looked after."

## The last 30 days

<!-- block: band-week -->

The lowest line in the chart counts only the time when temperature and drying power were right together.

<iframe class="home-panel-card__iframe" title="Share of each day inside the band, last 30 days" src="https://graphs.verdify.ai/d-solo/site-evidence-planning-quality/?orgId=1&panelId=10&theme=light&from=now-30d&to=now" width="100%" height="460" frameborder="0" loading="lazy"></iframe>

The last point is an unfinished day, and the single walls are not in this chart.

<!-- block: days -->

In the 33 days from November 19 to December 21, 2026 the greenhouse was too humid 15.1% of the time and too cold 9.9%, almost never too dry and never too hot. Nights were harder than days, with 72.6% inside the band against 86.0%. The best day was December 21 with 89.6%, the worst December 5 with 54.5%. On that day the outdoor air was just above freezing and almost 90% humid, and drying the greenhouse with it would often have cost more heat than the owner allows.

## What works

- **Cold.** From November 18 to December 22, 2026 the greenhouse stayed between 58.2 and 83.4 F. In the 16 hours below 20 F outdoors it was never more than about 1.2 F under its low line. In the night of January 25 to 26, 2026 it was down to −5.9 F outdoors, and the electric heater gave no heat. The furnace ran for 13 hours without a break and alone kept the greenhouse above 57 F.
- **Damp nights.** The rules open the vent and swap humid air for drier air from outside, never while the furnace burns. On 27 of the 33 nights the air stayed above the low drying line for at least four of the six hours after midnight. From October 1 to November 15 it had done so on none of 46 nights. But by the average of the north, east and west walls alone it was only about one night in five.
- **On its own.** On November 28, 2026 the network was gone for 196 minutes, and for about 15 of them the power too. The greenhouse stayed between 61.2 and 69.4 F.

## What does not

This list describes the weeks up to December 22, 2026. The worst comes first, and numbers without a date are from the same 33 days.

1. **Five weeks without water.** After November 17, 2026 the pots on the south and west walls got no automatic water for five weeks, because a new daily mist for the orchids held the only watering line at the time of their run. On December 22 the run was moved before the mist, and since then two missed runs in a row raise an urgent alert. [Water](/water) tells the whole story.
2. **The tank.** At the end of November 2026 the water of the hydroponic rack became too salty and too acidic, and for almost four weeks nobody was told. Since December 23, 2026 an alert watches the tank as long as the register lists plants in the rack. When the pH or the salt level has been out of range for 24 hours, the dashboard shows a warning, and at values that harm the plants the owner's phone rings too. It rang on the first morning.
3. **Two cold, damp walls.** The north and west walls were outside the band for four fifths of the time, too cold, too humid or both. The rules went by the average of four probes, and the south probe hangs in the warm air of the furnace, so the furnace stopped while the other walls were still cold. Since the controller update of December 2026 they go by the middle value of the probes instead.
4. **Drying, fogging and heating chased each other.** The vent opened to let humid air out, most often at the end of a furnace burn. Dry winter air came in, and after about half of the openings the average read too dry within six minutes, driven most by the warm south probe. So the fogger started while the vent was still open: 65% of all fog bursts began this way. Then the cold air had to be heated, and after 93% of the openings the furnace ran again within 15 minutes of the vent closing. Since the controller update of December 2026 the fogger waits until ten minutes after the drying.
5. **Too many starts.** Heaters, fans, vent and fogger started 127 times a day, and every start wears a machine. For an average day from October to April the simulation behind the rules had expected 29 to 44 starts and 87 to 94% of the time inside the band. It let the vent open one to ten times a day. The real one opened 24 times.
6. **Evenings.** From 4 to 8 PM the greenhouse was inside its band 56% of the time, in the other hours 82%. The orchid mist ran until about 7 PM, long after sunset, into air that cools and can hold less water. On the only two evenings with the new rules and without that mist it was about 95%. On December 23, 2026 the pauses of the mist were halved, so that it ends in the afternoon.
7. **Nobody was told.** For 209 days, until May 23, 2026, the electric heater gave no heat when the controller switched it on. It worked only for about four days in March, by its own hand switch. The controller's clock was wrong on 87 days of the summer that followed. No message reported either: the programs checked that a relay was on, not that heat arrived.

The repairs are on the maintainer's work list. What has been finished is in [the public repository](https://github.com/jvallery/verdify-platform/pulls?q=is%3Apr+is%3Amerged).

<figure class="media-figure"><a href="/static/photos/tzone-sensor-north.jpg"><img src="/static/photos/tzone-sensor-north.jpg" alt="A slim gray probe clipped to a wooden beam, next to water pipes and valves." loading="lazy"></a><figcaption>One of the four wall probes, on the north wall. Undated.</figcaption></figure>

## Wall by wall

<!-- block: walls -->

On each of the 33 days the south wall was too dry and the west wall too humid for at least 31% of the time. One setting for the whole greenhouse cannot be right for both.

## Month by month

<!-- block: months-band -->

The days before August 13, 2026 were counted in an older way. Our review of November 15, 2026 counted three months again: June 2026 came to 52.6% instead of 57.8%, July to 46.2% instead of 41.5%, and August to 43.5% instead of 34.5%. So do not compare months before September 2026 closely with later ones.

Up to December 22, 2026 the coldest and the hottest reading on record had a cause in common: a restart after which the controller did not get its settings back from the server. On April 5, 2026 its upper limit stood at 0 F. It opened the vent and ran both fans for more than three hours, with 36 F outdoors, and the greenhouse fell from 60.8 to 44.0 F. On September 4, 2026 a limit that was too low blocked the fogger on a hot afternoon, half an hour after the mist had used up its water for the day, and the greenhouse reached 100.6 F. Since November 16 the limits are part of the controller's software, and the band is in its own memory.

### Why before and after cannot be compared directly

Under the old software the greenhouse was inside its band 46.9% of the time from August 13 to November 14, 2026. The step to 77.9% looks large, but three things changed in the same days. The owner set the band wider: against the old band, the 33 days count 63.5%. The south probe came back after three months and lifted the average: the other three walls alone count 38.6%. And it got colder. The audit compared the same three walls on the same band in similar weather and found no clear gain, between 9 points less and 7 points more, with more starts and more gas.

## What we do not know yet

**Summer.** By December 22, 2026 the rules had never had to cool. In 2026 the old software cooled for five hours as early as February 9, with up to 71 F outdoors. The mark to beat is the summer of 2026 under the old software: 4.4 hours above 90 F from June to August, with up to 103 F outdoors.

**Growth.** All these numbers describe the air. By December 22, 2026 [the plants](/plants) had never been measured, so we cannot say whether they gain from it.

## How the share is counted

Since August 13, 2026 the day is cut into steps of five minutes. A step counts as inside when its mean temperature and its mean drying power both lie within the band of that moment. Steps without a reading do not count, nor do steps in which the sensors repeated one frozen value. For the greenhouse as a whole the average of the four wall probes counted until the controller update of December 2026, and their middle value since then. So its shares before and after that update do not compare directly; those of the single walls do. Where this page compares days with nights, a day lasts from sunrise to sunset.
