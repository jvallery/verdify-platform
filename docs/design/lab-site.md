# The lab site

How lab.verdify.ai is made, decided on December 22, 2026 (#2224). How it is published, and what to do when that fails: [runbook](../runbooks/lab-content-pipeline.md).

The site shows one real greenhouse as it is, to people who have never heard of it: its rules, its readings, its costs and its faults. It gives away the data, so that anybody can check it. A page holds three kinds of numbers only: a fixed fact, a finding with its date, or a block that fills itself from the readings. So no sentence turns wrong by standing still. What stays private is in `AGENTS.md` ("Keep private details out").

## Change a sentence

1. Change the file in `deploy/k8s/lab-content/pages/` on a branch. `/start/contact` is `start__contact.md`. On that page the link to `/climate` needs its full address: the site build takes a bare `/climate` for the page next door, and `/start/climate` is an old address.
2. Run `.venv/bin/python scripts/check-lab-pages.py`. It names every mistake. CI runs it too.
3. Merge when the checks are green. The sentence is on the site within 70 minutes. To take it back, revert the pull request.

The merge changes the ConfigMap `verdify-lab-pages`. A small Argo CD Application, maintained outside this repository, applies it without a production release. Once an hour the publisher fills the blocks, writes the data files, runs the output guard and builds the site. If a step fails, the last good site stays up.

`climate.md` is the pattern for a block, a photo and a chart. Photos stay in the object store, because they can be withdrawn from there but never from a public history; `photos.yaml` lists the approved ones, with the picture that other sites show next to a link to this one. How to add or withdraw a photo is in the runbook.

## The eleven pages

| Address | The question it answers | Blocks |
|---|---|---|
| `/` | What is this, and is it all right? | `band-week`, `attention` |
| `/greenhouse` | What is controlled here, and why is it hard? | `walls` |
| `/climate` | What are the rules, and what if something fails? | `band-values` |
| `/record` | How good is it, and what is broken? | `band-week`, `walls`, `months-band`, `days` |
| `/plants` | What grows here, and what do we not know? | `plants` |
| `/water` | Who gets water, when, and did it arrive? | `watering`, `tank-soil`, `months-water` |
| `/energy` | What does it use and cost, and how sure is that? | `months-use`, `light` |
| `/ai` | Why did the AI stop, and what is it good for? | `reviews` |
| `/built` | How do the parts fit, and how is it changed? | |
| `/data` | What can I download, and where are the gaps? | `files` |
| `/start/contact` | Who runs this, and how do I reach them? | |

## Blocks

A block is the line `<!-- block: NAME -->` with an empty line before and after it. `scripts/lab-numbers.py` puts a table or a list there, with the day or time of its last reading. A block without data says so.

| Block | What it shows |
|---|---|
| `band-week` | Last day, 7 and 30 days inside the band: both, temperature, drying power; best and worst wall |
| `attention` | At most 8 things outside their range, and since when: tank, watering, walls, sensors, reviews |
| `walls` | Each wall, 30 days: inside the band (both, temperature, drying power), too cold, warm, humid, dry |
| `months-band` | 12 months: inside the band, coldest, warmest, furnace hours |
| `days` | 30 days: inside the band, coldest, warmest, outdoor low, machine starts, furnace hours, gallons |
| `band-values` | The four edges of the band at solar midnight, sunrise, solar noon and sunset |
| `watering` | Each program: when and how much; each water line, 14 days: runs done, short, missed |
| `tank-soil` | Each sensor of the tank and the soil: last reading, the range it should have, its state |
| `plants` | Each plant in the register: name, place, since when |
| `months-water` | 12 months: gallons, gallons a day |
| `months-use` | 12 months: kWh of heater, of lamps, of fogger, fans and vent; therms; gallons; dollars |
| `light` | 7 and 30 days: mean, darkest and brightest day, full days, days left out |
| `reviews` | Number of daily reviews, days without one, day of the last |
| `files` | Each data file: rows, first and last day, size; every column with its unit and meaning |

## Views and data files

The publisher's login reads only its own schema, so the database itself limits what the site can say. Eight views there are made for the site:

- `lab_day`, a day: time inside the band, machine starts, metered electricity
- `lab_wall_day`, a day and a wall: minutes inside, below and above the band
- `lab_band`, one of the 16 values of the band
- `lab_watering`, a watering program that is switched on
- `lab_watering_run`, a planned watering run: done, short or missed
- `lab_water_day`, a day: gallons through the meter
- `lab_tank`, the tank: whether each value is in its range
- `lab_review_day`, a day with a daily review, without its text

`scripts/lab-export-csv.py` writes three files, new each time: `verdify-daily.csv` (a row a day) and `verdify-hourly.csv` (a row an hour), both with the whole history, and `verdify-columns.csv` (unit and meaning of every column). Pages link to `/data`, not to a file.

## Old addresses

The old site had 119 other addresses. Each stands in the `aliases` of the page that took it over, and the site build writes a redirect there. The check refuses an address of `old-addresses.txt` that no page takes over.

| Goes to | Old addresses |
|---|---|
| `/` | cameras, start, start/overview, greenhouse/cameras |
| `/greenhouse` | greenhouse/{equipment,structure,zones}, greenhouse/zones/{center,east,north,south,west} |
| `/climate` | forecast, start/climate, climate/{controller,cooling,heating,humidity}, greenhouse/{operations,how-the-greenhouse-operates,how-it-works}, data/forecast, reference/{ai-tunables,planner-contract,safety}, intelligence/safety-architecture |
| `/record` | evidence, dashboards, reference/known-limits, intelligence/{known-limits,broken}, start/evidence, data/{operations,planning-quality}, dashboards/operations, evidence/{operations,planning-quality,planner,decision-quality} |
| `/plants` | crops, growing, greenhouse/crops/{basil,canna,canna-lilies,citrus,cucumbers,herbs,lettuce,orchid,vanda-orchids,peppers,strawberries,tomatoes}, growing/{basil,herbs}, greenhouse/{crops,growing} |
| `/water` | hydro, irrigation, greenhouse/{hydroponics,irrigation,fertigation,soil}, climate/{irrigation,water}, water/irrigation |
| `/energy` | resource-cost, economics, greenhouse/lighting, climate/lighting, start/{resource-use,resource-cost}, data/economics, evidence/economics |
| `/ai` | ai-greenhouse, ai-greenhouse-control, automated-greenhouse, faq, intelligence, start/ai-greenhouse, reference/{faq,lessons,planning-loop,intelligence,context-window}, intelligence/{faq,lessons,planning,context-window}, data/baseline-vs-iris, evidence/baseline-vs-iris, greenhouse/lessons, operations/lessons-learned, platform/planning |
| `/built` | architecture, firmware-change-protocol, fcp, reference, reference/{architecture,build-notes,related-work,firmware-change-protocol}, intelligence/{architecture,build-notes,related-work,firmware-change-protocol} |
| `/data` | data-model, data/hourly-performance, reference/data-model, intelligence/data |
| `/start/contact` | about, press, verdify, story, contact, start/{about,press}, reference/{about,press} |

The 266 daily plan pages leave the site; the plans stay in the database. The web server sends `/plans`, `/data/plans` and all below them to "Daily plans" on `/ai`, the old hourly files to `/data` and tag pages to `/`, each with a temporary redirect (302), so the decision can be reversed.
