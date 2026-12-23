---
title: How it was built
description: How the parts fit together, why only one program may talk to the controller, and how a change reaches the greenhouse.
aliases:
  - reference/architecture
  - intelligence/architecture
  - architecture
  - reference/build-notes
  - intelligence/build-notes
  - reference/related-work
  - intelligence/related-work
  - reference/firmware-change-protocol
  - intelligence/firmware-change-protocol
  - firmware-change-protocol
  - fcp
  - reference
---

Verdify is a small controller in the greenhouse, one program that talks to it, a database that keeps the readings, and a website that shows them. The climate needs only the first of these; without the others we would know less, but the greenhouse would stay warm. All the program code is [public](https://github.com/jvallery/verdify-platform). The nine climate rules are one file of it, with 672 lines on December 22, 2026.

## The parts

<div class="system-map">
<div class="system-node"><strong>Sensors and machines</strong><p>Probes on four walls, a weather station and meters. Heaters, vent, fans, fogger, valves and lamps.</p></div>
<div class="system-node"><strong>Controller</strong><p>A small computer with relays on the wall. It reads the sensors, applies the nine rules and waters by its own clock.</p></div>
<div class="system-node"><strong>The one writer</strong><p>The only program that sends the controller a value. It also collects every reading.</p></div>
<div class="system-node"><strong>Database</strong><p>Keeps the readings, every switch of a machine, and each value that was sent and confirmed.</p></div>
<div class="system-node"><strong>Dashboard</strong><p>Here the owner, signed in, sets the band and the watering times.</p></div>
<div class="system-node"><strong>Daily review</strong><p>An AI reads the stored numbers every morning and writes a short review. It does not change a setting.</p></div>
<div class="system-node"><strong>This site</strong><p>Fixed texts with fresh numbers from the database. It only reads.</p></div>
</div>

Most readings travel from the sensors through the controller and the one writer into the database, and from there to the dashboard, the review and this site. Those of the electricity meter and of the probe in the tank reach the one writer without the controller. A setting travels the other way: from the dashboard through the one writer to the controller.

## Why only one writer

Two programs that both believe they are in charge undo each other's work: one opens the vent, the other shuts it, and afterwards nobody can say who wanted what. So exactly one program may send values to the controller, and only one copy of it runs. Everything else goes through this program, the dashboard included.

It sends a value, reads back what the controller has stored, and reports it when the two differ. This has a price. While this program restarts, a new value has to wait. The climate does not wait, because the controller does not need the program for its rules. The lamps are the exception: another small program switches them through a home automation server.

## How a change reaches the greenhouse

The owner can change the band and the watering times without new software. A click in the dashboard reached the controller after 3.4 seconds (median of 32 tries, November 2026).

A change of the rules needs new software for the controller, and that takes five steps:

<div class="flow-steps">
<div class="flow-step"><strong>One version</strong><p>The software is built from one exact version of the public code.</p></div>
<div class="flow-step"><strong>Tests</strong><p>A simulated greenhouse runs through a whole year of weather, minute by minute, with the new rules and with a reference. Every difference is an error.</p></div>
<div class="flow-step"><strong>Signature</strong><p>The finished software is signed. What is loaded later must match the signature and its checksum.</p></div>
<div class="flow-step"><strong>Refusal</strong><p>The release stops while an urgent alert is open (only the one for the tank does not count), while the last reading is older than five minutes, or when the old version is not at hand for the way back.</p></div>
<div class="flow-step"><strong>Check</strong><p>Afterwards the controller must report the new version and send good readings.</p></div>
</div>

The refusal is strict, for better and worse. On December 22, 2026 two unresolved alerts about missed watering stood in the way of any new software, even an urgent repair. A person can overrule the refusal, but has to give a reason, and that is recorded.

## Dates

- **December 2023:** The greenhouse got its new shell.
- **August 5, 2025:** The first reading was stored.
- **March 24, 2026:** The AI wrote its first climate plan.
- **November 15, 2026:** Our review showed what the plans had brought.
- **November 16, 2026:** The planner was switched off, and the nine rules began.
- **December 22, 2026:** An [audit](https://github.com/jvallery/verdify-platform/blob/main/docs/reviews/platform-audit-2026-12-22.md) checked the whole system.

## What we would do again, and what not

- **Again: the rules next to the machines.** Networks and servers fail. The climate goes on without them.
- **Not again: a planner before a check that its plans arrive.** [What the AI did, and what it does now](/ai) tells that story.
- **Not again: trust in a switch.** In May 2026 a fertilizer valve opened 45 times and passed almost no water, and no program noticed. [Water](/water) tells that one.
