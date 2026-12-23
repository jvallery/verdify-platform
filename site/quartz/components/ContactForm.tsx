import { QuartzComponentConstructor } from "./types"

// Sends the form of /start/contact in the background and says on the page how it went. Without this
// script the form still works: the API answers a plain post with a redirect to the page and ?sent=1.
export default (() => {
  function ContactForm() {
    return null
  }

  ContactForm.afterDOMLoaded = `
(function () {
  function setup() {
    var form = document.getElementById("verdify-contact-form");
    var status = document.getElementById("verdify-contact-status");
    if (!form || !status || form.dataset.contactReady) return;
    form.dataset.contactReady = "true";
    var submit = form.querySelector('button[type="submit"]');
    var thanks = "Thank you. We have your message.";
    function say(text, isError) {
      status.textContent = text;
      status.style.color = isError ? "var(--fault-red)" : "var(--dark)";
    }
    if (new URLSearchParams(window.location.search).get("sent") === "1") say(thanks);
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      submit.disabled = true;
      say("Sending...");
      fetch(form.action, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.fromEntries(new FormData(form))),
        cache: "no-store",
      })
        .then(function (response) {
          if (response.status === 429) throw new Error("Too many attempts. Try again later.");
          if (response.status >= 500) throw new Error("Unavailable right now. Please try again in a few minutes.");
          if (!response.ok) throw new Error("The message was not accepted. Check the required fields and try again.");
          form.reset();
          say(thanks);
        })
        .catch(function (error) {
          say(error.message || "The message could not be sent.", true);
        })
        .finally(function () {
          submit.disabled = false;
        });
    });
  }
  document.addEventListener("nav", setup);
  setup();
})();
`
  return ContactForm
}) satisfies QuartzComponentConstructor
