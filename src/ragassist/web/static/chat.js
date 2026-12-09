// Chat client. Every string from the server is inserted with textContent, never as HTML.
(function () {
  "use strict";
  const log = document.getElementById("log");
  const form = document.getElementById("ask");
  const input = document.getElementById("question");
  const sources = document.getElementById("sources");
  const csrf = form.dataset.csrf;
  const labels = JSON.parse(document.getElementById("group-labels").textContent || "{}");
  let busy = false;

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function post(url, body) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify(body),
    });
  }

  function highlight(number) {
    document.querySelectorAll(".passage").forEach((s) => {
      const on = s.dataset.n === String(number);
      s.classList.toggle("active", on);
      if (on) s.scrollIntoView({ block: "nearest", behavior: "smooth" });
    });
    document.querySelectorAll(".log li:last-child .cite").forEach((c) => {
      c.classList.toggle("active", c.dataset.n === String(number));
    });
  }

  function tabs(groups) {
    const wrap = el("span", "tabs");
    groups.forEach((g) => wrap.append(el("span", "tab g-" + g, labels[g] || g)));
    return wrap;
  }

  function showSources(citations) {
    sources.replaceChildren();
    sources.className = citations.length ? "" : "shelf-empty";
    if (!citations.length) {
      sources.textContent = "Nothing cited: the documents you can read did not confirm an answer.";
      return;
    }
    citations.forEach((c) => {
      const box = el("article", "passage");
      box.dataset.n = String(c.number);
      const head = el("header");
      head.append(el("span", "n", String(c.number)), el("h3", null, c.source));
      const who = el("p", "who-reads");
      who.append(document.createTextNode("Readable by "), tabs(c.groups || []));
      box.append(head, el("blockquote", null, c.text), who);
      sources.append(box);
    });
  }

  function escalateForm(answer) {
    const wrap = el("div", "escalate");
    const label = el("label", null, "Add details for the person who picks this up (optional)");
    const note = el("textarea");
    note.maxLength = 1000;
    note.rows = 2;
    label.append(note);
    const button = el("button", "secondary", "Ask a person");
    button.type = "button";
    button.addEventListener("click", async () => {
      button.disabled = true;
      button.textContent = "Sending…";
      let text = "Could not reach the escalation queue. Try again in a minute.";
      try {
        const res = await post("/api/escalations", {
          question_id: answer.question_id, token: answer.escalation_token, note: note.value,
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok) text = "Sent to a person as ticket #" + data.escalation_id + ". They will follow up.";
      } catch (_) { /* keep the message above */ }
      wrap.replaceChildren(el("p", "meta", text));
    });
    wrap.append(label, button);
    return wrap;
  }

  function render(answer) {
    const item = el("li", "answer" + (answer.outcome === "refused" ? " refused" : ""));
    if (answer.outcome === "answered") {
      const p = el("p", "reading");
      answer.sentences.forEach((s, i) => {
        if (i) p.append(document.createTextNode(" "));
        p.append(document.createTextNode(s.text));
        s.citations.forEach((n) => {
          const c = el("button", "cite", String(n));
          c.type = "button";
          c.dataset.n = String(n);
          c.setAttribute("aria-label", "Show cited passage " + n);
          c.addEventListener("click", () => highlight(n));
          p.append(c);
        });
      });
      const n = answer.citations.length;
      item.append(p, el("p", "meta", "Cited from " + n + " passage" + (n === 1 ? "" : "s") + "."));
    } else {
      item.append(el("p", "reading", answer.message));
      item.append(el("p", "meta", "Nothing was guessed. You can hand the question to a person."));
      if (answer.question_id && answer.escalation_token) item.append(escalateForm(answer));
    }
    showSources(answer.citations);
    return item;
  }

  function failure(message) {
    const item = el("li", "answer failed");
    item.append(el("p", "reading", message));
    return item;
  }

  async function ask(question) {
    if (busy) return;
    busy = true;
    form.querySelector("button").disabled = true;
    document.getElementById("empty")?.remove();
    log.append(el("li", "question", question));
    const pending = el("li", "answer pending", "Searching the documents you can read…");
    pending.setAttribute("aria-busy", "true");
    log.append(pending);
    pending.scrollIntoView({ block: "end" });
    try {
      const res = await post("/api/ask", { question });
      const data = await res.json().catch(() => ({}));
      if (res.status === 401) {
        pending.replaceWith(failure("Your session has ended. Sign in again to keep asking."));
        window.setTimeout(() => { window.location.href = "/login"; }, 1500);
      } else if (!res.ok) {
        const detail = typeof data.detail === "string" ? data.detail : "the server could not answer";
        pending.replaceWith(failure("No answer: " + detail + "."));
      } else {
        pending.replaceWith(render(data));
      }
    } catch (_) {
      pending.replaceWith(failure("No answer: the server is unreachable. Check your connection and ask again."));
    }
    busy = false;
    form.querySelector("button").disabled = false;
    log.lastElementChild.scrollIntoView({ block: "end" });
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const question = input.value.trim();
    if (!question) return;
    input.value = "";
    ask(question);
  });
  document.querySelectorAll(".example").forEach((b) => {
    b.addEventListener("click", () => ask(b.textContent));
  });
})();
