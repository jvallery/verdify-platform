---
title: The data
description: The readings of the greenhouse as files to download, what their columns mean, and where the gaps are.
aliases:
  - data/hourly-performance
  - reference/data-model
  - intelligence/data
  - data-model
---

Three files hold what the greenhouse has measured since August 5, 2025: one line for each day, one line for each hour, and a list that explains the columns. They are written new every hour, and anybody can download them for free.

<!-- block: files -->

## Known gaps and wrong values

| What is missing or wrong | When | What to do with it |
|---|---|---|
| No measurements at all | August 11 to 19 and November 27 to December 4, 2025; February 10, 2026 | These days and hours are left out. The first and the last day of a gap hold only some hours. Shorter gaps show as missing hours. |
| No outdoor readings | August 5 to 22 and October 17 to 20, 2025; September 6 to 8, 2026 | The fields are empty, except for a few hours. |
| No readings at the south wall | April 14 to 18 and August 2 to November 14, 2026 | The values for the whole greenhouse come from the other three walls. Do not compare them with other months. |
| The electric heater was switched on but gave no heat | October 26, 2025 to May 23, 2026 | Count its hours and minutes as zero. |
| Valves were open, but hardly any water came | February 18 to March 8, 2026 | Trust the gallons, not the hours of the fogger and the drip line. |
| Water of the days before | August 7 and 19, September 7 and December 4, 2025; July 26, 2026 | The meter counted on while nothing was recorded, and all of that water stands on the day the readings came back. August 19 holds the water of eight days. |
| The controller's clock was up to two hours fast | July 5 to September 30, 2026 | The times in the files are right. But the band came too early, which made the share of time with the right temperature 2 to 3 points lower. |
| The light meter shows 20 to 40% more than before for the same sun | Since December 7, 2026 | We do not know why. Do not compare the days before with the days after. |

Two sensors are left out, because their values cannot be used. The one for carbon dioxide jumped from about 500 to about 3,100 ppm on May 30, 2026 and has stayed there. The soil probe at the west wall has shown exactly 100% since November 25, 2026.

Some columns begin late, because the sensor or the count is new or the older values were wrong: the starts of the machines on October 17, electricity on October 21, the tank on November 15, light on November 25, and the soil at the south wall on November 26, 2026.

Until December 22, 2026 a rule in the database deleted single readings after a year, and those from August 5 to December 17, 2025 were already gone. On that day the rule was switched off, and the climate readings came back from an old copy.

## How to read it

- The daily file counts days in Mountain Time. The hourly file gives each hour in Mountain Time and in UTC. Calculate with UTC, because each fall one local hour comes twice.
- An empty field means that there is no value we can trust. A zero is a real zero.
- In the list of columns, "the house" is the average of the probes on the four walls.
- A share in the band is measured against the band of that time. The band became wider on November 16, 2026, so [shares from before and after do not compare directly](/record). Before August 13, 2026 the shares were also counted in an older way.
- The minutes of a machine come from its switching messages. Where these do not match the record of the day, the minutes are empty.

## What is not in it

Nothing about people is in the files. If you miss something, or want to publish something made from the data, write to us on [the contact page](/start/contact).
