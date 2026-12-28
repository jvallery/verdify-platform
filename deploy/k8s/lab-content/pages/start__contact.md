---
title: People and contact
description: Who runs the greenhouse, how to write to us, and how to describe Verdify in one correct sentence.
aliases:
  - start/about
  - about
  - reference/about
  - press
  - start/press
  - reference/press
  - verdify
  - story
  - contact
---

Write to us about corrections, technical questions, press or an idea for working together; we will not put you on a mailing list. If you are looking for numbers, the readings of the greenhouse are [free to download](/data).

We store your name, reply email, affiliation, topic and message so we can answer you, along with your browser details, the page you came from and a scrambled form of your network address. Your message also goes to us by email, and there is no automatic deletion of these records.

<form class="verdify-contact-form" id="verdify-contact-form" method="post" action="https://api.verdify.ai/api/v1/public/contact">
  <div class="verdify-contact-grid">
    <label>
      <span>Name</span>
      <input name="name" type="text" autocomplete="name" minlength="2" maxlength="120" required>
    </label>
    <label>
      <span>Reply email</span>
      <input name="email" type="email" autocomplete="email" minlength="5" maxlength="254" required>
    </label>
  </div>
  <div class="verdify-contact-grid">
    <label>
      <span>Topic</span>
      <select name="topic">
        <option value="build">Build notes</option>
        <option value="control">Controls and safety</option>
        <option value="data">Data or telemetry</option>
        <option value="collaboration">Collaboration</option>
        <option value="press">Press</option>
        <option value="correction">Correction</option>
        <option value="other">Other</option>
      </select>
    </label>
    <label>
      <span>Affiliation</span>
      <input name="affiliation" type="text" autocomplete="organization" maxlength="160">
    </label>
  </div>
  <label>
    <span>Message</span>
    <textarea name="message" rows="8" minlength="20" maxlength="4000" required></textarea>
  </label>
  <label class="verdify-contact-hp" aria-hidden="true">
    <span>Website</span>
    <input name="website" type="text" tabindex="-1" autocomplete="off">
  </label>
  <div class="verdify-contact-actions">
    <button type="submit">Send message</button>
    <p id="verdify-contact-status" role="status" aria-live="polite"></p>
  </div>
</form>

<style>
.verdify-contact-form {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  margin: 1.5rem 0 2rem;
}

.verdify-contact-grid {
  display: grid;
  gap: 1rem;
  grid-template-columns: repeat(2, minmax(0, 1fr));
}

.verdify-contact-form label {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
  font-weight: 700;
}

.verdify-contact-form input,
.verdify-contact-form select,
.verdify-contact-form textarea {
  border: 1px solid var(--lightgray);
  border-radius: 6px;
  background: var(--light);
  color: var(--dark);
  font: inherit;
  font-weight: 400;
  line-height: 1.35;
  padding: 0.65rem 0.75rem;
}

.verdify-contact-form textarea {
  resize: vertical;
}

.verdify-contact-actions {
  align-items: center;
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem 1rem;
}

.verdify-contact-actions button {
  border: 1px solid var(--tertiary);
  border-radius: 6px;
  background: var(--tertiary);
  color: var(--light);
  cursor: pointer;
  font: inherit;
  font-weight: 700;
  padding: 0.65rem 0.9rem;
}

.verdify-contact-actions button:disabled {
  cursor: wait;
  opacity: 0.62;
}

#verdify-contact-status {
  margin: 0;
}

.verdify-contact-hp {
  left: -10000px;
  position: absolute;
  top: auto;
}

@media all and (max-width: 700px) {
  .verdify-contact-grid {
    grid-template-columns: 1fr;
  }
}
</style>

## Who we are

<figure class="media-figure"><a href="/static/photos/jason-and-james-2.jpeg"><img src="/static/photos/jason-and-james-2.jpeg" alt="Jason and James Vallery side by side in the greenhouse, in front of the open controller box and the water valves." loading="lazy"></a><figcaption>Jason and James Vallery in the greenhouse. Undated.</figcaption></figure>

Verdify began as a greenhouse that Jason Vallery and his son James built together, and the two of them run it. In the photo they stand in front of the open box of the controller, the small computer that switches the fans, the heaters and the valves.

**Jason Vallery** works in cloud product leadership at VAST Data (as of December 2026). He also founded Longmont NextWave and speaks about practical, local AI literacy. You can find him on [LinkedIn](https://www.linkedin.com/in/jvallery) and [GitHub](https://github.com/jvallery).

**James Vallery** studies computer science at the University of Colorado Boulder (as of December 2026). He builds software and hackathon projects. One of them is Token Gauge, made at HackCU 12, which keeps track of what programs spend on AI services. You can find him on [LinkedIn](https://www.linkedin.com/in/james-vallery-583855212) and [GitHub](https://github.com/jrvallery).

## What this site stores about you

This site counts its visits with Google Analytics and loads its fonts from Google. The form stores what you fill in, the time, the page you came from, the kind of browser you use, the number of your request and a scrambled form of your network address, which we need against spam. What you write also goes to the owner by e-mail. Before you can send the form, a check by Cloudflare makes sure that you are a person. For that, Cloudflare sees your network address. The form stores the result of the check.

## For press

The name is spoken VER-duh-fy. The greenhouse stands in Longmont, Colorado.

One sentence that is correct: "Verdify is a 367-square-foot greenhouse in Longmont, Colorado, whose rules, readings and code are public."

An AI does not run it. One planned the climate until November 16, 2026, and [the page about the AI](/ai) says what came of that. Since then the controller has kept the climate by [fixed rules](/climate), and an AI writes a review once a day.

If you quote a number from this site, please quote its date too, because many numbers here change every day. If you find a mistake, here or in print, tell us with the form above. The address of the page and the sentence that is wrong are enough.

This photo is for the press. A click opens it, ready to save.

<figure class="media-figure"><a href="/static/photos/exterior-night-snow.jpg"><img src="/static/photos/exterior-night-snow.jpg" alt="The greenhouse on a snowy night, lit from inside, with a large bare tree and a brick wall in front of it." loading="lazy"></a><figcaption>The greenhouse on a snowy night, December 2023.</figcaption></figure>
