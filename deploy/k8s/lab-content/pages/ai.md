---
title: "The AI: from planner to reviewer"
description: An AI wrote the climate plans for almost eight months. We measured the result and took it out of the control.
aliases:
  - start/ai-greenhouse
  - ai-greenhouse
  - ai-greenhouse-control
  - automated-greenhouse
  - reference/faq
  - intelligence/faq
  - faq
  - data/baseline-vs-iris
  - evidence/baseline-vs-iris
  - reference/lessons
  - greenhouse/lessons
  - intelligence/lessons
  - operations/lessons-learned
  - reference/planning-loop
  - reference/intelligence
  - intelligence
  - intelligence/planning
  - platform/planning
  - reference/context-window
  - intelligence/context-window
---

From March 24 to November 16, 2026 an AI wrote the climate plans for this greenhouse. We measured what they brought. A fresh plan was not measurably better than an old one, and on many days the plan never reached the controller, so we took the AI out of the control. Since then it reads the numbers of each day and writes a review. It switches nothing and changes no setting.

## What we tried

The idea was that an AI that reads the weather forecast can prepare the greenhouse for it, for example by cooling early on a sunny morning. The AI is a large language model, and we call it Iris. It was woken about nine times a day: at midnight, sunrise, solar noon and sunset, twice in the afternoon, and when the weather left the forecast. Each time it read the sensors, the forecast and its own notes, and decided whether to write a new plan, for up to three days ahead. From March 24 to November 16, 2026 it wrote 725 plans, about three a day.

A plan never switched a machine. Each step of it held 15 wishes, such as how far to cool ahead of a sunny noon, or how many gallons of mist a day may use. A fixed table turned the wishes into 39 settings, and the controller worked with those.

## What we measured

In November 2026 we compared the plans with the record. The numbers come from [our review of November 15](https://github.com/jvallery/verdify-platform/blob/main/docs/reviews/greenhouse-control-effectiveness-review-2026-11-15.md), and points are percentage points of the time inside the band, the range that the owner sets.

| Question | Answer | How sure is that? |
|---|---|---|
| Did the plans arrive? | Often not. On 44 of the 94 days from August 13 to November 14, 2026 the controller confirmed no value of any plan. | Counted. From April 11 to August 5, 2026 the controller had confirmed at least one value on every day. |
| Do sensible settings help? | Yes, by 8.4 points against the fixed values that the controller used after a restart, until its settings arrived. | Between 3.8 and 13.1 points. Part of it may be the season. |
| Was a fresh plan better than an old one? | By 1.7 points. | Between −5.7 and +9.1 points, so it may be chance. |
| Did the AI judge its own plans well? | No. From August 13 to September 29 it gave them 6.6 of 10 on the days when nothing arrived, and 4.4 on the other days. In October there was no difference. | Counted. |

The comparison of fresh and old plans fell into October, when there was little to cool, and it could not see an effect smaller than 10 to 16 points. So a small gain is possible. We could not find one.

## What we did instead

On November 16, 2026 we switched the planner off, and nine fixed rules in the controller took over. [How the controller keeps the climate](/climate) explains them. Of the controller's 102 climate settings, 100 were deleted.

The building is probably the reason why planning brought so little. It is small and light, and it keeps neither warmth nor coolness for long. What a plan did in the morning was mostly gone by the evening.

## The daily review

<!-- block: reviews -->

Every morning the AI gets the stored numbers of the day before and writes a short review for the owner. Its figures were right: the [audit of December 22, 2026](https://github.com/jvallery/verdify-platform/blob/main/docs/reviews/platform-audit-2026-12-22.md) compared 750 of them with the record, and all matched. Only the electricity was about 15% too low, because the record itself was.

Its search for causes was weak. The pots on two walls got no automatic water for five weeks. Of the 34 reviews in that time 28 named it, never in the first paragraph, and none found out what kept the watering line busy. The review of December 21 is a good example. It reported 89.6% of the time inside the band, 8.3 points more than in the week before, and 36 starts of the furnace, all correct. It saw no clear fault. It did not say that the pots had missed their water again that day, or that the hydroponic tank was far out of range.

Part of that was our doing. We had not told the AI what the watering line delivered, and it saw only the alerts of the last 24 hours, so a lasting fault dropped out of its sight on the second day. Up to December 22, 2026 it proposed a change of the band three times. The owner made none of them.

**Pictures.** Once a day a second AI model writes a caption for a picture from each of the two cameras. For much of 2026 it described the pictures several times a day and also gave the plants marks. That was not a measurement. From November 9 to December 22, 2026 the weekly average of its marks for the plants at the south and west walls lay between 6.7 and 7.5 of 10. The missing water does not show in it, but from November 19 to December 5 no pictures were described at all.

**Program code.** Most of the code here is written together with AI agents, and so are the texts of this site. Of the last 200 changes up to December 22, 2026, about 150 name Claude as co-author. The audit was AI work too: eleven agents wrote 110 findings, and a second group tried to refute each one. None fell as a whole, but 75 had to be corrected in a figure, a cause or the scope. Every change to the code passes automatic tests, and [new software for the controller](/built#how-a-change-reaches-the-greenhouse) has to pass more than that.

## What we learned

1. **Check first that a plan arrives.** On the 44 days when nothing reached the controller, the AI wrote 159 plans, marked them and drew lessons from them.
2. **Never let the planner mark its own work.** In August and September 2026 ours liked the plans that never arrived better than the others.
3. **Put the fast part next to the machine.** A rule that runs in the controller every second needs no network, no server and no AI.
4. **A list of faults is worth more than a grade.** December 21, 2026 was the best day in the first five weeks of the rules, with 89.6% of the time inside the band. The pots were still without water.

## Daily plans

From March to November 2026 this site published a page for almost every day, with the plan, its reasons and its result. We took these pages off the site, because the planner is retired and because their hourly tables were shifted by half a day. The texts are kept. If you want to read them, write to us on [the contact page](/start/contact).
