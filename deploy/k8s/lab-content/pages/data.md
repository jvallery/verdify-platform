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

This is what we knew on December 23, 2026. Later gaps show as missing days, missing hours or empty fields.

| What is missing or wrong | When | What to do with it |
|---|---|---|
| No measurements at all | August 11 to 19 and November 27 to December 4, 2025; February 10, 2026 | These days and hours are left out. The first and the last day of a gap hold only some hours. Shorter gaps show as missing hours. |
| No outdoor readings | August 5 to 22 and October 17 to 20, 2025; September 6 to 8, 2026 | The fields are empty, except for a few hours. The outdoor humidity is also missing seven times between August 26 and November 22, 2025, for 7 to 13 hours each. |
| No readings at the south wall | April 14 to 18 and August 2 to November 14, 2026 | The values for the whole greenhouse come from the other three walls. Do not compare them with other months. |
| No readings of the tank | November 20 to 25, 2026 | The fields are empty. |
| The electric heater was switched on but gave no heat | October 26, 2025 to May 23, 2026 | Count its hours and minutes as zero. Only from March 22 to 26, 2026 did it heat, by its own hand switch. Those 135 kWh or so are in no file. |
| The hours of the fogger are wrong | September 7, 2025 to February 5, 2026 | Its messages were not stored. The files show it on without a break until September 14 and off after that, although the meter counted water in the hours of dry air, when the fogger works. Do not use them. |
| Too many hours of fans, fog and mist | August 8 (center and fan 2), September 6 and 7, 2026 (fogger and center) | An "off" message was lost, so the count ran on for 1 to 17 hours. The water meter or the electricity meter counted far less than such a run needs. Do not use these hours. |
| Machine hours in a gap | About 20 days between August 6, 2025 and August 10, 2026 | The daily file counts a machine on through a gap as it stood before. August 19, 2025 shows 20 hours of fan, although the readings began at 6:50 PM. The hourly file counts only the hours with readings. |
| Valves were open, but hardly any water came | February 18 to March 8, 2026 | Trust the gallons, not the hours of the fogger and the drip line. |
| Water of the days before | August 7 and 19, September 7 and December 4, 2025; July 26 and August 10, 2026 | The meter counted on while nothing was recorded, and all of that water stands on the day the readings came back. August 19 holds the water of eight days. |
| The gallons are not exact | January 3 to February 16, March 9 to 23 and April 2 to 30, 2026 | Until March two counters wrote into one column. Until February 16 most days are 2 to 7 gallons too low, and the 28 gallons of February 10 are missing. In March single days are up to 80 too high: March 22 shows 142 where about 62 ran. In April the counter often fell back to zero, and the first gallons after that were not counted: most days are 1 to 8 too low, April 21 is 28 too low. From May to November the same cost about 130 gallons in all. |
| Jumps of the water meter | Eleven days from August 7 to September 24, 2025; May 14, 15, 16 and 31, 2026 | The counter rose by 27 to 357 gallons within 1 to 12 minutes, mostly faster than the line can carry. The files leave these jumps out. |
| The controller's clock was up to two hours fast | July 5 to September 30, 2026 | The times in the files are right. But the band came too early, which made the share of time with the right temperature 2 to 3 points lower. |
| The light meter shows more than before for the same sun | Since December 7, 2026 | On clear days in December 2026 it was 20 to 45% more. An older light meter in the greenhouse rose with it, so something that had shaded both was probably gone. Do not compare the days before with the days after. |

Two sensors are left out, because their values could not be used. The one for carbon dioxide cannot see less than 430 ppm, and it shows more by day than at night, the wrong way round for a place with plants. On May 30, 2026 a wrong formula of ours made it worse: from then on it read about 3,100 ppm all day. Since December 23, 2026 its readings are no longer stored. The soil probe at the west wall showed exactly 100% from November 25, 2026 on.

Some columns begin late, because the sensor or the count is new or the older values were wrong: the starts of the machines on October 17, electricity on October 21, the tank on November 15, light on November 25, and the soil at the south wall on November 26, 2026.

Until December 22, 2026 a rule in the database deleted single readings after a year, and those from August 5 to December 17, 2025 were already gone. On that day the rule was switched off, and the climate readings came back from an old copy. Those of the electricity meter followed on December 23. They are not in the files, which give electricity only from October 21, 2026 on.

## How to read it

- The daily file counts days in Mountain Time. The hourly file gives each hour in Mountain Time and in UTC. Calculate with UTC, because each fall one local hour comes twice.
- An empty field means that there is no value we can trust. A zero is a real zero, except where the table above says otherwise.
- In the list of columns, "the house" is the average of the probes on the four walls until the controller update of December 2026, and their middle value since then: the mean of the two probes between the highest and the lowest. The change alone lowers the temperature of the house in the files by about 1 F, although nothing got colder. The day of the update is a mix of both.
- A share in the band is measured against the band of that time. The band became wider on November 16, 2026, so [shares from before and after do not compare directly](/record). Before August 13, 2026 the shares were also counted in an older way.
- The minutes of a machine come from its switching messages. Where these do not match the record of the day, the minutes are empty.

## What is not in it

Nothing about people is in the files. If you miss something, or want to publish something made from the data, write to us on [the contact page](/start/contact).
