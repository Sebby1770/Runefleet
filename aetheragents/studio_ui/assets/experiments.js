/* A paired experiment uses one server submission and recorded runs on both sides. */
(() => {
  "use strict";
  const { el, button, icon, vector, download } = window.StudioUI;
  const title = (heading, ...rest) => el("div", "rf-title", el("h2", "", heading), ...rest);
  const tools = (...items) => el("div", "rf-tools", ...items);
  const card = (...items) => el("section", "rf-card xp-card", ...items);
  const note = (text) => el("p", "xp-note", text);
  const field = (name, input) => el("label", "dp-field", el("span", "", name), input);
  const problem = () => {
    const p = el("p", "rf-alert");
    p.setAttribute("role", "alert");
    return p;
  };
  const qty = (n, name) => number(n) + " " + name + (n === 1 ? "" : "s");
  const number = (n, digits = 1) => n.toLocaleString(undefined, { maximumFractionDigits: digits });
  const percent = (n) => (n == null ? "—" : number(n) + "%");
  const ms = (n) =>
    n == null
      ? "—"
      : n >= 1000
        ? number(n / 1000, 2) + " s"
        : n > 0 && n < 1
          ? "<1 ms"
          : number(n) + " ms";
  const cost = (n) => (n == null ? "—" : n > 0 && n < 0.000001 ? "<$0.000001" : "$" + number(n, 6));
  const date = (t) =>
    new Date(1000 * t).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    });
  const metric = (name, value) =>
    el("span", "xp-metric", el("small", "", name), el("strong", "", value));
  const badge = (key, label) =>
    el("span", "xp-badge xp-" + key, label || key[0].toUpperCase() + key.slice(1));
  const verdict = (d) =>
    d.status === "completed"
      ? badge(d.verdict, d.verdict === "pass" ? "Passed" : "Hold")
      : badge(d.status);
  const versions = (d) => "v" + d.baseline_version + " → v" + d.candidate_version;
  const targets = (d) =>
    d.workflow_name + " · " + versions(d) + " · " + d.suite_name + " v" + d.suite_version;
  const live = (d) => d.status === "running" || d.status === "queued";
  const phase = (t) => (t.passed == null ? t.status : t.passed ? "passed" : "failed");
  const delta = (d) => {
    if (d.candidate.pass_pct == null || d.baseline.pass_pct == null || d.status !== "completed")
      return "—";
    const diff = d.candidate.pass_pct - d.baseline.pass_pct;
    return (diff > 0 ? "+" : "") + number(diff) + " pp";
  };

  // Render the measured pass rate as the circumference. Unevaluated runs
  // contribute neither successes nor failures to a partial result.
  function arm(d, key, label) {
    const info = d[key];
    const circle = (cls, extra = {}) =>
      vector("circle", {
        cx: 60,
        cy: 60,
        r: 50,
        fill: "none",
        class: cls,
        pathLength: 100,
        ...extra,
      });
    const ring = el(
      "div",
      "xp-ring",
      vector(
        "svg",
        { viewBox: "0 0 120 120", "aria-hidden": "true" },
        circle("xp-ticks", { r: 58, "stroke-dasharray": "0.45 1.55" }),
        circle("xp-track"),
        circle("xp-fill", { "stroke-dasharray": (info.pass_pct || 0) + " 100" }),
      ),
      el("strong", "", percent(info.pass_pct)),
      el("span", "", "Pass rate"),
    );
    return el(
      "div",
      "xp-arm xp-" + key,
      ring,
      el(
        "div",
        "xp-stats",
        el("h2", "", label, el("span", "", "v" + d[key + "_version"])),
        el(
          "div",
          "xp-metrics",
          metric("Runs passed", info.passed + " / " + info.evaluated),
          metric("P95 latency", ms(info.p95_ms)),
          metric("Total tokens", number(info.tokens)),
          metric("Total cost", cost(info.cost_usd)),
        ),
      ),
    );
  }
  function scores(d) {
    const diff = el(
      "div",
      "xp-delta",
      el("span", "", "Pass rate change"),
      el("strong", "", delta(d)),
    );
    diff.title = "Candidate pass rate minus baseline pass rate, in percentage points";
    return el(
      "div",
      "xp-scores xp-dark",
      arm(d, "baseline", "Baseline"),
      diff,
      arm(d, "candidate", "Candidate"),
    );
  }

  function create(host) {
    const root = document.querySelector('[data-panel="experiments"]');
    const dialog = el("dialog", "xp-modal");
    document.body.append(dialog);
    const write = host.canOperate();
    const go = host.selectView;
    const back = () =>
      button("All experiments", () => go("experiments"), "rf-link dp-back", "back");
    const error = problem();
    let generation = 0,
      timer,
      pending;
    const post = (path, data) =>
      host.api("experiments" + path, {
        method: "POST",
        ...(data
          ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) }
          : {}),
      });
    function confirm(heading, content, label, act) {
      const ticket = generation,
        issue = problem();
      const cancel = button("Cancel", () => dialog.close());
      const submit = button(
        label,
        async () => {
          if (submit.disabled) return;
          cancel.disabled = submit.disabled = true;
          issue.textContent = "";
          try {
            const next = await act();
            if (ticket !== generation) return;
            dialog.close();
            if (next) go(next);
            else show(location.hash.split("/").slice(1).join("/"));
          } catch (e) {
            if (ticket === generation && e.name !== "AbortError") issue.textContent = e.message;
          } finally {
            cancel.disabled = submit.disabled = false;
          }
        },
        "button primary",
      );
      dialog.setAttribute("aria-label", heading);
      dialog.oncancel = (e) => {
        if (submit.disabled) e.preventDefault();
      };
      dialog.replaceChildren(el("h2", "", heading), ...content, issue, tools(cancel, submit));
      dialog.showModal();
      cancel.focus();
    }

    function index(data) {
      const all = data.experiments;
      const head = el(
        "header",
        "rf-head",
        el("h1", "", "Experiments"),
        tools(
          button("Refresh experiments", () => show(), "button secondary", "refresh", true),
          write
            ? button("New experiment", () => go("experiments/new"), "button primary", "plus")
            : null,
        ),
      );
      root.replaceChildren(head);
      if (!all.length) {
        const ready = host.library().some((f) => f.version > 1);
        root.append(
          el(
            "section",
            "rf-card xp-empty",
            el("span", "rf-emblem", icon("compare")),
            el("h2", "", "Compare two workflow versions"),
            note(
              "Use the same test cases on both versions. Repeat each pair to find inconsistent results and set latency or cost limits for the candidate.",
            ),
            note(
              ready
                ? "Choose a saved suite to run your first experiment."
                : "Save two versions of one workflow in Builder and a suite in Test lab to get started.",
            ),
            tools(
              button("Open builder", () => go("builder"), "button secondary", "builder"),
              button("Open Test lab", () => go("tests"), "button secondary", "flask"),
            ),
          ),
        );
        return;
      }
      const first = all[0];
      root.append(
        card(
          el(
            "div",
            "rf-title",
            el("div", "xp-id", note("Latest experiment"), title(first.name, verdict(first))),
            button("View results", () => go("experiments/" + first.id), "rf-link", "arrow"),
          ),
          note(targets(first)),
          scores(first),
        ),
      );
      const query = el("input", "xp-search");
      query.type = "search";
      query.placeholder = "Search experiments";
      query.setAttribute("aria-label", query.placeholder);
      const rows = el("div", "xp-list");
      function filter() {
        rows.replaceChildren();
        for (const d of all) {
          if (
            !(d.name + " " + targets(d) + " " + d.author + " " + d.verdict + " " + d.status)
              .toLowerCase()
              .includes(query.value.trim().toLowerCase())
          )
            continue;
          const item = button(d.name, () => go("experiments/" + d.id), "xp-entry");
          item.replaceChildren(
            el("span", "", el("strong", "", d.name), el("small", "", targets(d))),
            verdict(d),
            metric("Baseline", percent(d.baseline.pass_pct)),
            metric("Candidate", percent(d.candidate.pass_pct)),
            metric("Runs", d.finished + " / " + d.total),
            metric("Started", date(d.created)),
            icon("right"),
          );
          rows.append(item);
        }
        if (!rows.childElementCount) rows.append(note("No experiments match this search."));
      }
      query.oninput = filter;
      filter();
      root.append(card(title("Recent experiments", query), rows));
    }

    async function editor(data, workflowId, previous) {
      const ticket = generation;
      root.replaceChildren(back(), el("header", "rf-head", el("h1", "", "New experiment")), error);
      if (!write) {
        root.append(note("An operator can start a new experiment."));
        return;
      }
      const items = host.library().slice();
      const seeded = workflowId?.split("-")[1];
      if (seeded && !items.some((f) => f.blueprint_id === seeded)) {
        const { versions } = await host.api("blueprints/" + seeded);
        if (ticket !== generation) return;
        items.unshift(versions[0]);
      }
      const selected = seeded
        ? items.find((f) => f.blueprint_id === seeded)
        : items.find((f) => f.version > 1) || items[0];
      if (!selected) {
        root.append(
          card(
            title("Save a workflow in Builder"),
            note(
              seeded
                ? "This workflow is unavailable in this workspace."
                : "Experiments need two saved versions of a workflow and a suite from Test lab.",
            ),
            tools(button("Open builder", () => go("builder"), "button primary", "builder")),
          ),
        );
        return;
      }
      const workflow = el("select");
      for (const item of items)
        workflow.add(new Option(item.name + " · v" + item.version, item.blueprint_id));
      workflow.value = selected.blueprint_id;
      const heading = field("Workflow", workflow);
      const name = el("input");
      name.maxLength = 80;
      name.required = true;
      name.value = previous?.name || "";
      const area = el("div", "xp-layout");
      root.append(area);
      let loading = 0;
      async function load(seed, repeat) {
        const request = ++loading,
          key = workflow.value;
        error.textContent = "";
        area.replaceChildren(card(heading, note("Loading versions and suites…")));
        try {
          const [{ versions }, { suites }, pin] = await Promise.all([
            host.api("blueprints/" + key),
            host.api("test-suites?blueprint_id=" + key),
            repeat &&
              host.api("test-suites/" + repeat.suite_id + "?version=" + repeat.suite_version),
          ]);
          if (ticket !== generation || request !== loading) return;
          if (pin && pin.blueprint_id !== key)
            throw Error("The selected suite belongs to a different workflow.");
          if (repeat?.baseline_id && !versions.some((v) => v.id === repeat.baseline_id))
            throw Error("The selected baseline is unavailable for this workflow.");
          if (versions.length < 2 || !suites.length) {
            area.replaceChildren(
              card(
                heading,
                title(versions.length < 2 ? "Save another workflow version" : "Save a test suite"),
                note(
                  "An experiment compares two versions of the same workflow using one saved suite.",
                ),
                tools(
                  button(
                    "Open Test lab",
                    () => go("tests/" + versions[0].id),
                    "button secondary",
                    "flask",
                  ),
                  button("Open builder", () => go("builder"), "button secondary", "builder"),
                ),
              ),
            );
            return;
          }
          if (pin && !suites.some((s) => s.id === pin.id && s.version === pin.version))
            suites.unshift(pin);
          const chosen = seed ? versions.find((v) => v.id === seed) : versions[0];
          if (!chosen) throw Error("The selected candidate version is unavailable.");
          const candidate = el("select"),
            baseline = el("select"),
            suite = el("select"),
            repeats = el("select");
          for (const version of versions) {
            const label = "v" + version.version + " · " + version.name;
            baseline.add(new Option(label, version.id));
            candidate.add(new Option(label, version.id));
          }
          baseline.value =
            repeat?.baseline_id ||
            (versions.find((v) => v.version < chosen.version) || versions[0]).id;
          candidate.value = chosen.id;
          for (const [i, s] of suites.entries())
            suite.add(new Option(s.name + " · v" + s.version, i));
          if (pin)
            suite.value = String(
              suites.findIndex((s) => s.id === pin.id && s.version === pin.version),
            );
          for (let n = 1; n <= 3; n++) repeats.add(new Option(qty(n, "trial") + " per version", n));
          repeats.value = String(repeat?.repeats || 1);
          const limit = (value, max, step) =>
            Object.assign(el("input"), {
              type: "number",
              min: step === "any" ? "0" : "1",
              max,
              step,
              placeholder: "No limit",
              value: value ?? "",
            });
          const latency = limit(repeat?.max_latency_ms, "86400000", "1");
          const price = limit(repeat?.max_cost_usd, "1000000", "any");
          const submit = el("button", "button primary", icon("compare"), "Review experiment");
          submit.type = "submit";
          const blocked = problem();
          const form = el(
            "form",
            "rf-card xp-card",
            title("Setup"),
            el("div", "xp-pair", heading, field("Experiment name", name)),
            el(
              "div",
              "xp-pair",
              field("Baseline version", baseline),
              field("Candidate version", candidate),
            ),
            el("div", "xp-pair", field("Test suite", suite), field("Trials per case", repeats)),
            el("h2", "xp-divider", "Candidate limits"),
            el("div", "xp-pair", field("Latency (ms)", latency), field("Cost (USD)", price)),
            note(
              "Limits are checked after each candidate run. A cost limit requires reported cost. These checks do not cap spending.",
            ),
            blocked,
            tools(
              button("Cancel", () => go("experiments")),
              submit,
            ),
          );
          const aside = el("aside", "xp-stack");
          const flow = (control) => versions.find((v) => v.id === control.value);
          const current = () => suites[Number(suite.value)];
          const total = () => 2 * current().cases.length * Number(repeats.value);
          const liveAgents = () =>
            [flow(baseline), flow(candidate)].some((f) =>
              f.nodes.some((n) => n.operation === "agent"),
            );
          const warning = () =>
            el(
              "p",
              "xp-warning",
              "Server agents can call tools or incur provider charges on every run. Check both versions before starting.",
            );
          price.oninput = () =>
            price.setCustomValidity(
              price.value && price.valueAsNumber <= 0
                ? "Enter a positive cost or clear the field."
                : "",
            );
          name.oninput = () =>
            name.setCustomValidity(name.value.trim() ? "" : "Enter an experiment name.");
          function update() {
            const s = current(),
              runs = total();
            const same = baseline.value === candidate.value;
            const over = runs > data.limit;
            const a = flow(baseline).version,
              b = flow(candidate).version;
            name.placeholder = "Compare v" + a + " and v" + b;
            name.oninput();
            price.oninput();
            submit.disabled = same || over;
            aside.replaceChildren(
              el(
                "section",
                "xp-dark xp-cost",
                el("p", "xp-eyebrow", icon("compare"), "Run plan"),
                el("strong", "", qty(runs, "run")),
                el(
                  "p",
                  "",
                  qty(s.cases.length, "case") +
                    " × " +
                    qty(Number(repeats.value), "trial") +
                    " × 2 versions",
                ),
                el("div", "xp-pair", metric("Baseline", "v" + a), metric("Candidate", "v" + b)),
              ),
              card(
                title("Test cases", el("small", "", s.name + " · v" + s.version)),
                ...s.cases.map((c) =>
                  el(
                    "details",
                    "xp-input",
                    el("summary", "", c.name, el("small", "", qty(c.checks.length, "check"))),
                    el("pre", "", c.prompt),
                  ),
                ),
                note("Each trial uses the same input and checks on both versions."),
              ),
            );
            blocked.textContent = same
              ? "Choose different versions."
              : over
                ? "This workspace accepts up to " +
                  data.limit +
                  " runs per experiment. Reduce the trial count or choose a smaller suite."
                : "";
            if (liveAgents()) aside.append(warning());
          }
          for (const control of [candidate, baseline, suite, repeats]) control.onchange = update;
          form.onsubmit = (event) => {
            event.preventDefault();
            if (submit.disabled) return;
            const s = current();
            const values = {
              name: name.value.trim(),
              baseline_id: baseline.value,
              candidate_id: candidate.value,
              suite_id: s.id,
              suite_version: s.version,
              repeats: Number(repeats.value),
              max_latency_ms: latency.value ? latency.valueAsNumber : null,
              max_cost_usd: price.value ? price.valueAsNumber : null,
            };
            const content = [
              note(values.name + " · " + s.name + " v" + s.version),
              el(
                "div",
                "xp-pair",
                metric("Baseline", baseline.selectedOptions[0].text),
                metric("Candidate", candidate.selectedOptions[0].text),
              ),
              note(
                "Start " +
                  qty(total(), "run") +
                  " in this workspace. Runs continue if you close this tab. Deployment settings stay unchanged.",
              ),
            ];
            if (values.max_latency_ms)
              content.push(
                note("Candidate latency limit · " + ms(values.max_latency_ms) + " per run"),
              );
            if (values.max_cost_usd)
              content.push(
                note("Candidate cost limit · " + cost(values.max_cost_usd) + " per run"),
              );
            if (liveAgents()) content.push(warning());
            confirm("Review experiment", content, "Start " + qty(total(), "run"), async () => {
              // A timeout after server admission must not duplicate any work.
              const signature = JSON.stringify(values);
              if (pending?.signature !== signature)
                pending = {
                  signature,
                  key: Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) =>
                    n.toString(16).padStart(2, "0"),
                  ).join(""),
                };
              const result = await post("", { ...values, request_key: pending.key });
              if (ticket === generation) pending = null;
              return "experiments/" + result.id;
            });
          };
          area.replaceChildren(form, aside);
          update();
        } catch (e) {
          if (ticket !== generation || request !== loading || e.name === "AbortError") return;
          error.textContent = e.message;
          area.replaceChildren(card(heading, tools(button("Retry", () => load(seed, repeat)))));
        }
      }
      workflow.onchange = () => load();
      await load(workflowId, previous);
    }

    function decision(d) {
      const actions = tools();
      const limits = [];
      if (d.max_latency_ms != null) limits.push("Latency ≤ " + ms(d.max_latency_ms));
      if (d.max_cost_usd != null) limits.push("Cost ≤ " + cost(d.max_cost_usd));
      const pass = d.verdict === "pass",
        active = live(d);
      const name = active
        ? d.finished + " of " + d.total + " runs finished"
        : pass
          ? "Candidate passed every trial"
          : "Hold candidate";
      const message = active
        ? d.running +
          " running · " +
          d.queued +
          " queued. You can close this page and return later."
        : pass
          ? qty(d.cases.length, "case") +
            " × " +
            qty(d.repeats, "trial") +
            " · " +
            d.candidate.checks_passed +
            " of " +
            d.candidate.checks_total +
            " checks passed"
          : d.reasons.join(" · ");
      if (active && write)
        actions.append(
          button(
            "Cancel experiment",
            () => {
              confirm(
                "Cancel experiment",
                [
                  note(
                    "Stop queued and running trials? Finished results stay available. Cancellation cannot reverse tool calls already made.",
                  ),
                ],
                "Stop remaining runs",
                async () => {
                  await post("/" + d.id + "/cancel");
                },
              );
            },
            "small-button",
            "stop",
          ),
        );
      if (d.report_id)
        actions.append(
          button(
            "View candidate report",
            () => go("tests/report/" + d.report_id),
            "small-button",
            "flask",
          ),
        );
      else if (write && pass)
        actions.append(
          button(
            "Create test report",
            () => {
              confirm(
                "Create test report",
                [
                  note(
                    "Save one result per case from the candidate’s first trial in Test lab. All repeats and optional limits remain in this experiment.",
                  ),
                  note("No new runs will start. Review the saved report before deploying."),
                ],
                "Save report",
                async () => {
                  const report = await post("/" + d.id + "/report");
                  return "tests/report/" + report.report_id;
                },
              );
            },
            "small-button",
            "flask",
          ),
        );
      const banner = el(
        "section",
        "xp-decision xp-" + d.verdict,
        icon(active ? "clock" : pass ? "check" : "alert"),
        el(
          "div",
          "",
          el("h2", "", name),
          el("p", "", message),
          limits.length ? el("p", "", "Candidate limits per run · " + limits.join(" · ")) : null,
        ),
        actions,
      );
      banner.setAttribute("role", "status");
      return banner;
    }

    function outcome(trial, armName, action, other) {
      const key = phase(trial);
      const result = el(
        "div",
        "xp-side",
        el("div", "rf-title", el("strong", "", armName), badge(key)),
        note([ms(trial.duration_ms), cost(trial.cost_usd), qty(trial.tokens, "token")].join(" · ")),
      );
      if (trial.run_id)
        result.append(
          button(
            "Inspect " + armName.toLowerCase(),
            () => action(() => host.inspect(trial.run_id)),
            "rf-link",
            "right",
          ),
        );
      if (trial.reasons.length) result.append(el("p", "xp-reason", trial.reasons.join(" · ")));
      const descriptions = {
        contains: "Contains",
        excludes: "Excludes",
        max_length: "Max characters",
        equals: "Equals",
        nonempty: "Is not empty",
      };
      for (const [i, check] of trial.checks.entries()) {
        const evidence = el(
          "details",
          "xp-check xp-" + (check.passed ? "ok" : "bad"),
          el(
            "summary",
            "",
            icon(check.passed ? "check" : "close"),
            el(
              "span",
              "",
              el("span", "sr-only", check.passed ? "Passed · " : "Failed · "),
              check.node + " · " + descriptions[check.kind],
            ),
          ),
          check.value ? el("div", "", note("Expected"), el("pre", "", check.value)) : null,
          note(check.truncated ? "Actual · preview truncated" : "Actual"),
          el("pre", "", check.actual ?? "No output"),
        );
        evidence.open = !check.passed || other.checks[i]?.passed === false;
        result.append(evidence);
      }
      return result;
    }

    function cases(d, state) {
      const ticket = generation;
      const tabs = el("div", "xp-tabs");
      const list = el("div", "xp-cases");
      const choices = card(
        title("Test cases", el("small", "", qty(d.repeats, "trial") + " per case")),
        tabs,
        list,
      );
      const evidence = card();
      evidence.classList.add("xp-evidence");
      const alert = problem();
      const action = async (run) => {
        const pair = state.pair;
        alert.textContent = "";
        try {
          await run();
        } catch (e) {
          if (ticket === generation && pair === state.pair && e.name !== "AbortError")
            alert.textContent = e.message;
        }
      };
      function select(pair, link = true) {
        const index = Math.floor(pair / d.repeats);
        const trial = pair % d.repeats;
        const item = d.cases[index];
        const a = item.baseline[trial],
          b = item.candidate[trial];
        state.pair = pair;
        if (link) state.auto = false;
        if (link) history.replaceState(null, "", "#experiments/" + d.id + "/" + (pair + 1));
        for (const row of list.querySelectorAll("button"))
          row.setAttribute("aria-pressed", Number(row.value) === index);
        const controls = el("div", "xp-tabs");
        if (d.repeats > 1)
          for (let i = 0; i < d.repeats; i++) {
            const t = button(
              "Trial " + (i + 1),
              () => {
                select(index * d.repeats + i);
                evidence
                  .querySelector(".xp-tabs button[aria-pressed=true]")
                  ?.focus({ preventScroll: true });
              },
              "",
            );
            t.setAttribute("aria-pressed", i === trial);
            controls.append(t);
          }
        const compare = button(
          "Compare outputs",
          () => action(() => host.compareRuns(a.run_id, b.run_id)),
          "small-button",
          "compare",
        );
        compare.disabled = !(a.run_id && b.run_id && a.passed != null && b.passed != null);
        alert.textContent = "";
        evidence.replaceChildren(
          title(item.name, badge(item.change)),
          el("pre", "xp-prompt", item.prompt),
          el("div", "rf-title", controls, compare),
          alert,
          el(
            "div",
            "xp-pair xp-results",
            outcome(a, "Baseline", action, b),
            outcome(b, "Candidate", action, a),
          ),
        );
      }
      const firstTrial = (c) => {
        const failure = c.candidate.findIndex((t) => t.passed === false);
        const improved = c.baseline.findIndex((t) => t.passed === false);
        return failure >= 0 ? failure : Math.max(0, improved);
      };
      function draw(filter, link) {
        state.filter = filter;
        for (const tab of tabs.children) tab.setAttribute("aria-pressed", tab.value === filter);
        const indices = [];
        list.replaceChildren();
        for (const [i, c] of d.cases.entries()) {
          if (filter && c.change !== filter) continue;
          indices.push(i);
          const row = button(
            c.name,
            () => {
              select(i * d.repeats + firstTrial(c));
              if (evidence.getBoundingClientRect().top > innerHeight * 0.7)
                evidence.scrollIntoView({ block: "start" });
            },
            "xp-case",
          );
          row.value = i;
          const results = el("span", "xp-outcomes");
          for (const [key, label] of [
            ["baseline", "Baseline"],
            ["candidate", "Candidate"],
          ]) {
            if (key === "candidate") results.append(icon("arrow"));
            const values = c[key].map(phase);
            const caption = label + " · " + values.join(", ");
            const dots = el(
              "span",
              "xp-dots",
              el("span", "sr-only", caption),
              ...values.map((key) =>
                el(
                  "span",
                  "xp-" + key,
                  icon(
                    key === "passed"
                      ? "check"
                      : key === "failed"
                        ? "close"
                        : key === "expired" || key === "cancelled"
                          ? "minus"
                          : "clock",
                  ),
                ),
              ),
            );
            dots.title = caption;
            results.append(dots);
          }
          row.replaceChildren(
            el("span", "xp-name", el("strong", "", c.name), el("small", "", c.change)),
            results,
            icon("right"),
          );
          list.append(row);
        }
        if (!indices.length) {
          draw("", link);
          return;
        }
        const preferred =
          indices.find((i) => d.cases[i].change === "regression") ??
          indices.find((i) => d.cases[i].candidate.some((t) => t.passed === false)) ??
          indices.find((i) => d.cases[i].change !== "unchanged") ??
          indices[0];
        const current = state.auto ? -1 : Math.floor(state.pair / d.repeats);
        select(
          indices.includes(current)
            ? state.pair
            : preferred * d.repeats + firstTrial(d.cases[preferred]),
          link,
        );
      }
      for (const [key, label] of [
        ["", "All"],
        ["regression", "Regressions"],
        ["improvement", "Improved"],
        ["flaky", "Flaky"],
        ["unchanged", "Unchanged"],
      ]) {
        const n = key ? d.cases.filter((c) => c.change === key).length : d.cases.length;
        if (!n) continue;
        const tab = button(label + " (" + n + ")", () => draw(key, true), "");
        tab.value = key;
        tabs.append(tab);
      }
      draw(state.filter, false);
      choices.append(
        note(
          "Each row shows the baseline trials followed by the candidate trials. Select a case to review the evidence.",
        ),
      );
      return el("div", "xp-layout xp-review", choices, evidence);
    }

    function detail(d, state) {
      const ticket = generation;
      const focus = root.contains(document.activeElement) ? document.activeElement : null;
      const current = focus?.textContent;
      const brief = button(
        "Download brief",
        async () => {
          if (brief.disabled) return;
          brief.disabled = true;
          error.textContent = "";
          try {
            const file = await host.api("experiments/" + d.id + "/brief");
            if (ticket === generation)
              download(
                file.html,
                "experiment-" + d.id.slice(0, 8) + ".html",
                "text/html;charset=utf-8",
              );
          } catch (e) {
            if (ticket === generation && e.name !== "AbortError") error.textContent = e.message;
          } finally {
            brief.disabled = false;
          }
        },
        "button secondary",
        "download",
      );
      const main = el(
        "header",
        "rf-head",
        el(
          "div",
          "xp-id",
          el("div", "rf-title", el("h1", "", d.name), verdict(d)),
          note(targets(d)),
        ),
        tools(
          d.status === "completed" ? brief : null,
          button(
            "Open packages",
            () =>
              go(
                ["packages", d.candidate_id, d.suite_id, d.suite_version, d.baseline_id].join("/"),
              ),
            "button secondary",
            "package",
          ),
          write && !live(d)
            ? button(
                "Run again",
                () => go("experiments/repeat/" + d.id),
                "button primary",
                "repeat",
              )
            : null,
        ),
      );
      const nav = el(
        "div",
        "rf-title xp-nav",
        back(),
        tools(
          note(date(d.created) + " · " + d.author),
          button(
            "Refresh experiment",
            () => show(d.id + "/" + (state.pair + 1)),
            "button secondary",
            "refresh",
            true,
          ),
        ),
      );
      root.replaceChildren(
        nav,
        main,
        error,
        scores(d),
        decision(d),
        cases(d, state),
        note(
          "Pass rate includes finished evaluations. P95 uses completed runs and excludes queue time. A dash indicates unavailable data. Pass rate change is measured in percentage points.",
        ),
      );
      if (focus && current)
        [...root.querySelectorAll("button")]
          .find((b) => b.textContent === current)
          ?.focus({ preventScroll: true });
      if (!live(d)) return;
      async function follow() {
        if (ticket !== generation) return;
        if (document.hidden || document.querySelector("dialog[open]")) {
          timer = setTimeout(follow, 2500);
          return;
        }
        try {
          const fresh = await host.api("experiments/" + d.id);
          if (ticket !== generation) return;
          if (
            document.querySelector("dialog[open]") ||
            (fresh.status === d.status &&
              fresh.running === d.running &&
              fresh.finished === d.finished)
          ) {
            timer = setTimeout(follow, 1500);
            return;
          }
          detail(fresh, state);
        } catch (e) {
          if (ticket === generation && e.name !== "AbortError")
            error.textContent = e.message + " Refresh to reconnect.";
        }
      }
      timer = setTimeout(follow, 1500);
    }

    function hide() {
      generation++;
      clearTimeout(timer);
      dialog.close();
      dialog.replaceChildren();
    }
    async function show(path = "") {
      hide();
      const ticket = generation;
      error.textContent = "";
      root.replaceChildren(note("Loading experiments…"));
      try {
        const editing =
          /^new(?:\/(bp-[a-f0-9]{32}-v[1-9]\d*)(?:\/([a-f0-9]{32})\/([1-9]\d{0,9})(?:\/(bp-[a-f0-9]{32}-v[1-9]\d*))?)?)?$/.exec(
            path,
          );
        const again = /^repeat\/([a-f0-9]{32})$/.exec(path);
        if (!path || editing || again) {
          const [data, previous] = await Promise.all([
            host.api("experiments"),
            again && host.api("experiments/" + again[1]),
          ]);
          if (ticket !== generation) return;
          if (!path) index(data);
          else {
            const pin = editing?.[2]
              ? { suite_id: editing[2], suite_version: Number(editing[3]), baseline_id: editing[4] }
              : previous;
            await editor(data, previous?.candidate_id || editing?.[1], pin);
          }
          return;
        }
        const match = /^([a-f0-9]{32})(?:\/([1-9]\d?))?$/.exec(path);
        if (!match) throw Error("Invalid experiment address.");
        const d = await host.api("experiments/" + match[1]);
        if (ticket !== generation) return;
        const pair = match[2] ? Number(match[2]) - 1 : -1;
        if (pair >= d.total / 2) throw Error("That trial is unavailable.");
        detail(d, { pair, auto: pair < 0, filter: "" });
      } catch (e) {
        if (ticket !== generation || e.name === "AbortError") return;
        error.textContent = e.message;
        root.replaceChildren(back(), error, tools(button("Retry", () => show(path))));
      }
    }
    return {
      show,
      hide,
      destroy() {
        hide();
        pending = null;
        dialog.remove();
        root.replaceChildren();
      },
    };
  }
  window.StudioExperiments = Object.freeze({ create });
})();
