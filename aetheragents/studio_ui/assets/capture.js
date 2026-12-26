/* Build a local, editable Test lab draft. Only an explicit save persists request data. */
(() => {
  "use strict";
  const { el, button, icon } = window.StudioUI;
  const labels = {
    topic: "Required text",
    recorded: "Recorded output",
    candidate: "Candidate output",
    nonempty: "Nonempty output",
  };
  const saved = (item, id) => (Object.hasOwn(item.outputs, id) ? item.outputs[id] : null);
  function options(pair, output, policy) {
    const modes = new Map();
    const expect = (key, kind, value) => modes.set(key, { node: output.id, kind, value });
    // Monitoring is case-insensitive. Offer a literal check only for text observed
    // with this exact spelling, on one named output rather than all final nodes.
    const topic = policy.required_text;
    if (
      topic &&
      [pair.baseline, pair.candidate].some((x) => saved(x, output.id)?.includes(topic))
    ) {
      expect("topic", "contains", topic);
    }
    for (const [key, observed] of [
      ["recorded", pair.baseline],
      ["candidate", pair.candidate],
    ]) {
      const value = saved(observed, output.id);
      if (observed.status === "completed" && !observed.truncated && value?.trim()) {
        expect(key, "equals", value);
      }
    }
    expect("nonempty", "nonempty", "");
    return modes;
  }

  function create(job, flow, outputs, back, onDraft) {
    const rows = [];
    const form = el("form", "tc-form");
    const title = el("input", "bd-input");
    title.value = Array.from(job.name + " checks")
      .slice(0, 80)
      .join("");
    title.required = true;
    title.maxLength = 80;
    title.pattern = ".*\\S.*";
    const info = el("p", "tc-counter");
    info.setAttribute("role", "status");
    const make = el("button", "button primary", icon("flask"), "Open draft");
    make.type = "submit";
    const selected = () => rows.filter((r) => r.box.checked);
    const update = () => {
      const n = selected().length;
      info.textContent = n + " of " + job.total + " requests selected";
      make.disabled = !n;
      for (const row of rows) {
        row.card.classList.toggle("tc-included", row.box.checked);
        row.fields.disabled = !row.box.checked;
      }
    };
    const choose = (fn) => {
      for (const row of rows) row.box.checked = fn(row.pair);
      update();
    };
    const regressions = job.pairs.some((p) => p.prompt && p.change === "regression");
    const list = el("div", "tc-list");
    job.pairs.forEach((pair, i) => {
      if (!pair.prompt) return;
      const box = el("input");
      box.type = "checkbox";
      box.onchange = update;
      const name = "Request " + String(i + 1).padStart(2, "0");
      const badge = el("span", "tc-result tc-" + pair.change, pair.change);
      const agent = el("select", "bd-input");
      const mode = el("select", "bd-input");
      for (const output of outputs) agent.add(new Option(output.name, output.id));
      const preview = el("div", "tc-check");
      const evidence = el("details", "tc-evidence");
      let checks;
      const current = () => checks.get(mode.value);
      function describe() {
        const check = current();
        const label = {
          contains: "Contains (case-sensitive)",
          equals: "Equals",
          nonempty: "Is not empty",
        }[check.kind];
        preview.replaceChildren(
          el("small", "", label),
          check.value ? el("pre", "", check.value) : null,
        );
      }
      function updateAgent() {
        checks = options(
          pair,
          outputs.find((o) => o.id === agent.value),
          job.policy,
        );
        mode.replaceChildren(...Array.from(checks.keys(), (key) => new Option(labels[key], key)));
        const recommended = pair.change === "improvement" ? "candidate" : "recorded";
        mode.value = checks.has("topic")
          ? "topic"
          : checks.has(recommended) &&
              (recommended === "candidate" || pair.baseline.verdict === "pass")
            ? recommended
            : "nonempty";
        describe();
        const result = (name, item) =>
          el(
            "div",
            "",
            el("strong", "", name + " · " + item.verdict),
            el("pre", "", saved(item, agent.value) ?? "Output unavailable"),
            item.truncated ? el("small", "", "Preview shortened. Exact match unavailable.") : null,
          );
        evidence.replaceChildren(
          el("summary", "", "Compare saved outputs"),
          el(
            "div",
            "tc-pair",
            result("Recorded", pair.baseline),
            result("Candidate", pair.candidate),
          ),
        );
      }
      agent.onchange = updateAgent;
      mode.onchange = describe;
      if (job.policy.required_text) {
        const match = outputs.find((o) => options(pair, o, job.policy).has("topic"));
        if (match) agent.value = match.id;
      }
      updateAgent();
      const field = (label, input) => el("label", "bd-field", label, input);
      const fields = el(
        "fieldset",
        "tc-fields",
        field("Final agent", agent),
        field("Check source", mode),
        preview,
      );
      const card = el(
        "article",
        "rf-card tc-card",
        el("header", "", el("label", "", box, name), badge),
        el("p", "tc-prompt", pair.prompt),
        fields,
        evidence,
      );
      list.append(card);
      rows.push({ card, fields, box, pair, name, current });
    });
    if (!rows.length) throw Error("The original prompts are no longer available.");
    choose((p) => !regressions || p.change === "regression");
    const controls = el(
      "div",
      "rf-tools",
      regressions
        ? button("Regressions only", () => choose((p) => p.change === "regression"), "small-button")
        : null,
      button("Select all", () => choose(() => true), "small-button"),
      button("Clear selection", () => choose(() => false), "small-button"),
    );
    form.append(
      button("Back to rehearsal", back, "rf-link dp-back", "back"),
      el("header", "rf-head", el("h1", "", "Create test suite"), controls),
      el(
        "div",
        "tc-grid",
        el(
          "aside",
          "rf-card tc-config",
          el("div", "tc-kicker", icon("rehearsal"), "Rehearsal · " + job.endpoint),
          el("h2", "", job.name),
          el("p", "", flow.name + " · v" + flow.version),
          el("label", "bd-field", "Suite name", title),
          el(
            "p",
            "",
            "Choose a check for each request. You can edit prompts and add assertions in Test lab.",
          ),
          el(
            "p",
            "",
            "Review recorded data before saving. Saved tests are shared in this workspace and can outlive the original runs.",
          ),
          rows.length < job.total ? el("p", "", "Unavailable prompts have been omitted.") : null,
          info,
          make,
        ),
        list,
      ),
    );
    form.onsubmit = (event) => {
      event.preventDefault();
      if (!selected().length || !title.value.trim()) return;
      onDraft({
        name: title.value.trim(),
        cases: selected().map((row) => ({
          name: row.name,
          prompt: row.pair.prompt,
          checks: [row.current()],
        })),
      });
    };
    return form;
  }
  window.RehearsalTests = Object.freeze({ create });
})();
