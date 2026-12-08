// Chat client. Every string from the server is inserted with textContent, never as HTML.
(function () {
  "use strict";
  const log = document.getElementById("log");
  const form = document.getElementById("ask");
  const input = document.getElementById("question");
  const sources = document.getElementById("sources");

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function scroll() { window.scrollTo(0, document.body.scrollHeight); }

  function highlight(number) {
    document.querySelectorAll(".source").forEach((s) => {
      s.classList.toggle("active", s.dataset.n === String(number));
    });
    document.querySelectorAll(".cite").forEach((c) => {
      c.classList.toggle("active", c.dataset.n === String(number));
    });
  }

  function showSources(citations) {
    sources.replaceChildren();
    sources.classList.remove("muted");
    if (!citations.length) {
      sources.classList.add("muted");
      sources.textContent = "No sources: nothing was confirmed.";
      return;
    }
    citations.forEach((c) => {
      const box = el("div", "source");
      box.dataset.n = String(c.number);
      const h = el("h3");
      h.append(el("span", "n", String(c.number)), document.createTextNode(c.source));
      box.append(h, el("p", null, c.text));
      sources.append(box);
    });
  }

  function escalateForm(answer) {
    const wrap = el("div", "escalate");
    const note = el("textarea");
    note.maxLength = 1000;
    note.placeholder = "Optional: add details for the People team";
    const button = el("button", null, "Ask a person");
    button.type = "button";
    button.addEventListener("click", async () => {
      button.disabled = true;
      const res = await fetch("/api/escalations", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question_id: answer.question_id, token: answer.escalation_token, note: note.value }),
      });
      const data = await res.json().catch(() => ({}));
      wrap.replaceChildren(el("div", "meta", res.ok
        ? `Escalated as ticket #${data.escalation_id}. Someone will follow up.`
        : "Could not escalate right now. Please try again later."));
    });
    wrap.append(note, button);
    return wrap;
  }

  function render(answer) {
    const bubble = el("div", "msg bot" + (answer.outcome === "refused" ? " refused" : ""));
    if (answer.outcome === "answered") {
      const p = el("p");
      answer.sentences.forEach((s, i) => {
        if (i) p.append(document.createTextNode(" "));
        p.append(document.createTextNode(s.text));
        s.citations.forEach((n) => {
          const c = el("button", "cite", String(n));
          c.type = "button";
          c.dataset.n = String(n);
          c.title = "Show source " + n;
          c.addEventListener("click", () => highlight(n));
          p.append(c);
        });
      });
      bubble.append(p, el("div", "meta", "Answered from " + answer.citations.length + " source(s)."));
    } else {
      bubble.append(el("p", null, answer.message));
      bubble.append(el("div", "meta", "You can hand this question to a person."));
      if (answer.question_id && answer.escalation_token) bubble.append(escalateForm(answer));
    }
    showSources(answer.citations);
    return bubble;
  }

  async function ask(question) {
    log.append(el("div", "msg user", question));
    const pending = el("div", "msg bot thinking", "Searching the documents…");
    log.append(pending);
    scroll();
    try {
      const res = await fetch("/api/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "request failed");
      pending.replaceWith(render(data));
    } catch (err) {
      pending.replaceWith(el("div", "msg bot refused", "Something went wrong: " + err.message));
    }
    scroll();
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
