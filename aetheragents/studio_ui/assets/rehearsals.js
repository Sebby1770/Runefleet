/* Reuse recorded deployment requests. Only an explicit review can start candidate runs. */
(() => {
  "use strict";
  const { el, button, icon, vector, download } = window.StudioUI;
  const tools = (...items) => el("div", "rf-tools", ...items);
  const title = (label, ...items) => el("div", "rf-title", el("h2", "", label), ...items);
  const card = (...items) => el("section", "rf-card rh-card", ...items);
  const note = (text) => el("p", "rh-note", text);
  const field = (label, input) => el("label", "dp-field", el("span", "", label), input);
  const metric = (label, value) =>
    el("span", "rh-metric", el("small", "", label), el("strong", "", value));
  const number = (n, digits = 1) => n.toLocaleString(undefined, { maximumFractionDigits: digits });
  const percent = (n) => (n == null ? "—" : number(n) + "%");
  const money = (n) =>
    n == null ? "—" : n > 0 && n < 0.000001 ? "<$0.000001" : "$" + number(n, 6);
  const ms = (n) =>
    n == null
      ? "—"
      : n >= 1000
        ? number(n / 1000, 2) + " s"
        : n > 0 && n < 1
          ? "<1 ms"
          : number(n) + " ms";
  const count = (n, label, plural = label + "s") => n + " " + (n === 1 ? label : plural);
  const time = (t) =>
    new Date(t * 1000).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    });
  const live = (d) => d.status === "queued" || d.status === "running";
  const route = (d) =>
    [
      d.endpoint,
      "Revision " + d.revision,
      "Candidate v" + d.candidate_version,
      "Policy v" + d.policy_version,
    ].join(" · ");
  const badge = (kind, label) =>
    el("span", "rh-tag rh-" + kind, label || kind[0].toUpperCase() + kind.slice(1));
  const verdict = (d) =>
    d.status === "completed"
      ? badge(d.verdict, d.verdict === "pass" ? "Passed" : "Hold")
      : badge(d.status);
  const outcome = (p) =>
    p.change === "unchanged" && p.candidate.verdict === "breach" ? "recurring" : p.change;
  const changes = {
    improvement: "Improved",
    regression: "Regression",
    recurring: "Still failing",
    unchanged: "Still passing",
    incomplete: "Incomplete",
    pending: "Pending",
  };
  function issue() {
    const p = el("p", "rf-alert");
    p.setAttribute("role", "alert");
    return p;
  }
  function search(label) {
    const input = el("input", "rh-search");
    input.type = "search";
    input.placeholder = label;
    input.setAttribute("aria-label", label);
    return input;
  }
  function rules(policy) {
    const list = el("ul", "rh-rules", el("li", "", "Workflow completes"));
    if (policy.require_output) list.append(el("li", "", "Every final output has text"));
    if (policy.required_text) list.append(el("li", "", "Contains “" + policy.required_text + "”"));
    if (policy.forbidden_text)
      list.append(el("li", "", "Excludes “" + policy.forbidden_text + "”"));
    if (policy.max_latency_ms != null)
      list.append(el("li", "", "Latency ≤ " + ms(policy.max_latency_ms)));
    if (policy.max_cost_usd != null)
      list.append(el("li", "", "Reported cost ≤ " + money(policy.max_cost_usd)));
    return list;
  }

  // The ribbons share one scale. Each retained pair contributes exactly one unit
  // on both sides, including cancellations and gaps in retained evidence.
  function flowChart(pairs) {
    const states = ["pass", "breach", "other"];
    const color = ["#62ead1", "#ff91a7", "#aaa8cc"];
    const bucket = (t) => (t.verdict === "pass" ? 0 : t.verdict === "breach" ? 1 : 2);
    const matrix = states.map(() => states.map(() => []));
    pairs.forEach((pair, index) =>
      matrix[bucket(pair.baseline)][bucket(pair.candidate)].push(index),
    );
    const a = matrix.map((row) => row.reduce((x, y) => x + y.length, 0));
    const b = states.map((_, j) => matrix.reduce((n, row) => n + row[j].length, 0));
    const gap = 25;
    const unit =
      (132 - gap * (Math.max(a.filter(Boolean).length, b.filter(Boolean).length) - 1)) /
      pairs.length;
    const svg = vector("svg", {
      viewBox: "0 0 240 140",
      preserveAspectRatio: "none",
      "aria-hidden": "true",
    });
    const bars = vector("g", {}),
      ribbons = vector("g", {}),
      defs = vector("defs", {});
    svg.append(defs, ribbons, bars);
    function stacks(totals, x) {
      let top = (140 - unit * pairs.length - gap * (totals.filter(Boolean).length - 1)) / 2;
      const labels = el("div", "rh-ends");
      const starts = totals.map((n, i) => {
        if (!n) return 0;
        const y = top,
          h = n * unit;
        bars.append(vector("rect", { x, y, width: 6, height: h, rx: 2, fill: color[i] }));
        const label = el("span", "", n + " " + ["passed", "failed", "other"][i]);
        label.style.color = color[i];
        label.style.top = ((y + h / 2) / 140) * 100 + "%";
        labels.append(label);
        top += h + gap;
        return y;
      });
      return { labels, starts };
    }
    const from = stacks(a, 0),
      to = stacks(b, 234);
    for (const [i, row] of matrix.entries()) {
      for (const [j, group] of row.entries()) {
        if (!group.length) continue;
        const name = "rh-flow-" + i + "-" + j;
        defs.append(
          vector(
            "linearGradient",
            { id: name, gradientUnits: "userSpaceOnUse", x1: 6, x2: 234 },
            vector("stop", { offset: 0, "stop-color": color[i] }),
            vector("stop", { offset: 1, "stop-color": color[j] }),
          ),
        );
        for (const position of group) {
          const y = from.starts[i] + unit / 2,
            z = to.starts[j] + unit / 2;
          const description = "Request " + (position + 1) + " · " + states[i] + " → " + states[j];
          const d = `M6 ${y} C120 ${y} 120 ${z} 234 ${z}`;
          const thread = vector(
            "g",
            { class: "rh-thread", "data-pair": position },
            vector("title", {}, description),
            vector("path", {
              d,
              fill: "none",
              stroke: "url(#" + name + ")",
              "stroke-width": unit - 1.5,
              "stroke-opacity": i === j ? 0.35 : 0.72,
            }),
            vector("path", {
              d,
              fill: "none",
              stroke: "#fff",
              "stroke-opacity": 0.65,
              "stroke-width": 1.35,
            }),
            vector("circle", { cx: 120, cy: (y + z) / 2, r: 2.25, fill: "#fff" }),
          );
          ribbons.append(thread);
          from.starts[i] += unit;
          to.starts[j] += unit;
        }
      }
    }
    const chart = el("div", "rh-chart", from.labels, svg, to.labels);
    chart.setAttribute("role", "img");
    chart.setAttribute(
      "aria-label",
      pairs
        .map(
          (p, i) => "Request " + (i + 1) + ", " + p.baseline.verdict + " to " + p.candidate.verdict,
        )
        .join(". "),
    );
    return chart;
  }

  function summary(d) {
    function side(stats, label) {
      return el(
        "div",
        "rh-side",
        el("h2", "", label),
        el("strong", "rh-percent", percent(stats.pass_pct)),
        el(
          "small",
          "",
          stats.passed + " of " + count(stats.passed + stats.breached, "request") + " passed",
        ),
        el(
          "div",
          "rh-values",
          metric("P95 latency", ms(stats.p95_ms)),
          metric("Total cost", money(stats.cost_usd)),
        ),
      );
    }
    const delta =
      d.candidate.pass_pct == null || d.baseline.pass_pct == null || d.status !== "completed"
        ? null
        : d.candidate.pass_pct - d.baseline.pass_pct;
    const comparison = el(
      "div",
      "rh-flow",
      el(
        "p",
        "rh-caption",
        delta === null
          ? "Recorded → Candidate"
          : (delta > 0 ? "+" : "") + number(delta) + " pp · Pass rate change",
      ),
      flowChart(d.pairs),
    );
    return el(
      "section",
      "rh-hero",
      side(d.baseline, "Recorded traffic"),
      comparison,
      side(d.candidate, "Candidate v" + d.candidate_version),
    );
  }

  function create(host) {
    const root = document.querySelector('[data-panel="rehearsals"]');
    const go = host.selectView,
      write = host.canOperate();
    const back = () => button("All rehearsals", () => go("rehearsals"), "rf-link dp-back", "back");
    const error = issue(),
      modal = el("dialog", "rh-modal");
    document.body.append(modal);
    let epoch = 0,
      timer,
      pending;
    const post = (path, data) =>
      host.api("rehearsals" + path, {
        method: "POST",
        ...(data
          ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) }
          : {}),
      });
    function confirm(heading, content, action, commit) {
      const ticket = epoch,
        fail = issue();
      const cancel = button("Cancel", () => modal.close());
      const submit = button(
        action,
        async () => {
          if (submit.disabled) return;
          cancel.disabled = submit.disabled = true;
          fail.textContent = "";
          try {
            const next = await commit();
            if (ticket !== epoch) return;
            modal.close();
            go("rehearsals/" + next.id);
          } catch (e) {
            if (ticket === epoch && e.name !== "AbortError") fail.textContent = e.message;
          } finally {
            cancel.disabled = submit.disabled = false;
          }
        },
        "button primary",
      );
      modal.oncancel = (e) => {
        if (submit.disabled) e.preventDefault();
      };
      modal.setAttribute("aria-label", heading);
      modal.replaceChildren(el("h2", "", heading), ...content, fail, tools(cancel, submit));
      modal.showModal();
      cancel.focus();
    }
    function index({ rehearsals, partial }) {
      const controls = tools(
        button("Refresh rehearsals", () => show(), "button secondary", "refresh", true),
        write
          ? button("New rehearsal", () => go("rehearsals/new"), "button primary", "plus")
          : null,
      );
      const heading = el("header", "rf-head", el("h1", "", "Rehearsals"), controls);
      const intro = el(
        "section",
        "rh-intro",
        el("span", "rf-eyebrow", icon("rehearsal"), "Traffic replay"),
        el("h2", "", "How would another version handle real requests?"),
        el(
          "p",
          "",
          "Reuse recorded inputs and compare the candidate’s responses against the same monitoring checks. Live requests stay on the deployed version.",
        ),
      );
      root.replaceChildren(heading, intro);
      if (!rehearsals.length) {
        root.append(
          card(
            title("No rehearsals yet"),
            note(
              write
                ? "Choose an endpoint with recorded requests and another saved version of its workflow."
                : "An operator can start a rehearsal. Results will appear here.",
            ),
            tools(button("View endpoints", () => go("deployments"), "button secondary", "deploy")),
          ),
        );
        return;
      }
      const query = search("Search rehearsals"),
        rows = el("div", "rh-history");
      function draw() {
        rows.replaceChildren();
        for (const d of rehearsals) {
          if (
            ![d.id, d.name, d.author, d.workflow_name, route(d), d.verdict, d.status]
              .join(" ")
              .toLowerCase()
              .includes(query.value.trim().toLowerCase())
          )
            continue;
          const item = button(d.name, () => go("rehearsals/" + d.id), "rh-entry");
          const meter = (stats, label) =>
            el("span", "rh-meter", el("small", "", label), el("b", "", percent(stats.pass_pct)));
          item.replaceChildren(
            el(
              "span",
              "rh-name",
              el("strong", "", d.name),
              el("small", "", d.endpoint + " · " + time(d.created)),
            ),
            el("span", "rh-stack", verdict(d), d.stale ? badge("stale", "Outdated") : null),
            meter(d.baseline, "Recorded"),
            meter(d.candidate, "Candidate v" + d.candidate_version),
            metric(
              live(d) ? "Progress" : "Regressions",
              live(d) ? d.finished + " of " + d.total : d.regressions,
            ),
            icon("right"),
          );
          rows.append(item);
        }
        if (!rows.childElementCount) rows.append(note("No rehearsals match your search."));
      }
      query.oninput = draw;
      draw();
      root.append(
        card(
          title("Recent rehearsals", query),
          rows,
          partial ? note("Showing the 30 most recent rehearsals.") : null,
        ),
      );
    }
    async function editor(endpoint, pin) {
      const ticket = epoch;
      root.replaceChildren(back(), el("header", "rf-head", el("h1", "", "New rehearsal")), error);
      if (!write) {
        root.append(note("Only operators and admins can start rehearsals."));
        return;
      }
      const { deployments } = await host.api("deployments");
      if (ticket !== epoch) return;
      if (!deployments.length) {
        root.append(
          card(
            title("Deploy a tested workflow"),
            note("A rehearsal needs recorded requests from an endpoint."),
            tools(
              button("Open deployments", () => go("deployments"), "button secondary", "deploy"),
            ),
          ),
        );
        return;
      }
      const targets = el("select");
      for (const d of deployments) targets.add(new Option(d.name, d.name));
      if (endpoint && !deployments.some((d) => d.name === endpoint))
        targets.add(new Option(endpoint, endpoint));
      if (endpoint) targets.value = endpoint;
      targets.onchange = () => go("rehearsals/new/" + targets.value);
      const options = card(title("Replay settings"), field("Endpoint", targets));
      const area = el("div", "rh-stack", note("Reading recorded requests…"));
      root.append(el("div", "rh-editor", options, area));
      let data;
      try {
        data = await host.api("rehearsals/source/" + targets.value);
      } catch (e) {
        if (ticket === epoch && e.name !== "AbortError")
          area.replaceChildren(
            card(note(e.message), tools(button("Retry", () => editor(targets.value, pin)))),
          );
        return;
      }
      if (ticket !== epoch) return;
      const { runs, versions, policy, limit } = data;
      const candidate = el("select"),
        name = el("input"),
        selected = new Set();
      name.maxLength = 80;
      const pinRun = pin && !pin.startsWith("bp-") ? pin : null;
      const pinCandidate = pin && !pinRun ? pin : null;
      for (const v of versions) {
        const isLive = v.id === data.workflow_id;
        const option = new Option(
          "v" +
            v.version +
            " · " +
            v.name +
            (isLive ? " (live)" : v.available ? "" : " (unavailable)"),
          v.id,
        );
        option.disabled = isLive || !v.available;
        candidate.add(option);
      }
      const first = versions.find((v) => v.id !== data.workflow_id && v.available);
      const picked = pinCandidate
        ? versions.find((v) => v.id === pinCandidate && v.id !== data.workflow_id && v.available)
        : first;
      if (picked) candidate.value = picked.id;
      else {
        candidate.prepend(new Option("Select another version", ""));
        candidate.value = "";
        if (pinCandidate)
          error.textContent =
            "This candidate is unavailable or already deployed. Choose a different version.";
      }
      if (pinRun) {
        if (runs.some((r) => r.id === pinRun && r.selectable)) selected.add(pinRun);
        else error.textContent = "The selected request is unavailable for replay.";
      }
      const version = () => versions.find((v) => v.id === candidate.value);
      const defaults = () =>
        data.endpoint + (version() ? " · v" + version().version : "") + " replay";
      name.value = defaults();
      const info = note(""),
        limits = note(""),
        review = button("Review rehearsal", approve, "button primary", "rehearsal");
      const policyInfo = el(
        "details",
        "rh-policy",
        el("summary", "", "Monitoring policy v" + policy.version),
        rules(policy),
      );
      options.append(
        note(
          data.workflow_name +
            " · " +
            (data.paused ? "Paused" : "Live") +
            " v" +
            data.workflow_version +
            " · Revision " +
            data.revision,
        ),
        field("Candidate version", candidate),
        info,
        field("Rehearsal name", name),
        policyInfo,
      );
      if (!first)
        options.append(
          note("Save another version in Builder to compare against this endpoint."),
          tools(button("Open builder", () => go("builder"), "button secondary", "builder")),
        );
      const query = search("Search prompts or run IDs");
      const filters = el("select", "rh-search");
      filters.setAttribute("aria-label", "Filter recorded requests");
      for (const [value, text] of [
        ["", "All requests"],
        ["breach", "Breaches"],
        ["pass", "Passed"],
        ["scheduled", "Scheduled"],
        ["selected", "Selected"],
      ])
        filters.add(new Option(text, value));
      const list = el("div", "rh-samples");
      const bulk = button(
        "Add latest",
        () => {
          for (const r of choices()) if (r.selectable && selected.size < limit) selected.add(r.id);
          draw();
        },
        "small-button",
        "plus",
      );
      const clear = button(
        "Clear",
        () => {
          selected.clear();
          draw();
        },
        "small-button",
      );
      function choices() {
        return runs.filter(
          (r) =>
            (!filters.value ||
              r.verdict === filters.value ||
              (filters.value === "scheduled" && r.schedule_id) ||
              (filters.value === "selected" && selected.has(r.id))) &&
            [r.id, r.prompt, ...r.reasons]
              .join(" ")
              .toLowerCase()
              .includes(query.value.trim().toLowerCase()),
        );
      }
      function update() {
        limits.textContent =
          selected.size + " of " + limit + " selected · " + count(selected.size, "candidate run");
        review.disabled = !selected.size || !version() || !name.value.trim();
        bulk.disabled =
          selected.size >= limit || !choices().some((r) => r.selectable && !selected.has(r.id));
        clear.disabled = !selected.size;
        for (const input of list.querySelectorAll("input")) {
          input.disabled = !input.checked && selected.size >= limit;
        }
      }
      function draw() {
        list.replaceChildren();
        for (const r of choices()) {
          const check = el("input");
          check.type = "checkbox";
          check.value = r.id;
          check.checked = selected.has(r.id);
          check.setAttribute("aria-label", "Include request " + r.id.slice(0, 8));
          check.onchange = () => {
            if (check.checked) selected.add(r.id);
            else selected.delete(r.id);
            if (filters.value === "selected") draw();
            else update();
          };
          const meta = [
            "v" + r.workflow_version,
            "Revision " + r.revision,
            time(r.started),
            r.schedule_id ? "Scheduled" : "Direct",
            r.id.slice(0, 8),
          ].join(" · ");
          const body = el(
            "span",
            "rh-stack",
            el("span", "rh-prompt", r.prompt || r.blocked_reason || "Input unavailable"),
            el("small", "", meta),
            r.reasons.length ? el("small", "rh-reason", r.reasons.join(" · ")) : null,
          );
          const row = el(
            "label",
            "rh-sample",
            r.selectable ? check : icon("minus"),
            body,
            badge(r.verdict),
          );
          const inspect = button(
            "Inspect request " + r.id.slice(0, 8),
            () => inspectRun(r.id),
            "small-button",
            "right",
            true,
          );
          list.append(el("div", "rh-source", row, inspect));
        }
        if (!list.childElementCount)
          list.append(
            note(
              !runs.length
                ? "Send a request to the endpoint before starting a rehearsal."
                : "No requests match these filters.",
            ),
          );
        update();
      }
      function approve() {
        if (review.disabled) return;
        const values = {
          name: name.value.trim(),
          endpoint: data.endpoint,
          expected_revision: data.revision,
          policy_version: policy.version,
          candidate_id: candidate.value,
          run_ids: Array.from(selected),
        };
        const countText = count(values.run_ids.length, "run");
        const selection = el("ol", "rh-selection");
        for (const id of values.run_ids) {
          const r = runs.find((r) => r.id === id);
          selection.append(
            el(
              "li",
              "",
              el(
                "details",
                "",
                el("summary", "", "Request " + id.slice(0, 8) + " · v" + r.workflow_version),
                el("pre", "", r.prompt),
              ),
            ),
          );
        }
        confirm(
          "Review rehearsal",
          [
            title(values.name),
            note(
              "Start " +
                countText +
                " on v" +
                version().version +
                " using recorded inputs from " +
                data.endpoint +
                ". Monitoring policy v" +
                policy.version +
                " will assess both sides. Live routing stays on v" +
                data.workflow_version +
                ".",
            ),
            selection,
            el(
              "p",
              "rh-warning",
              version().uses_profiles
                ? "This version uses server agents. Replaying recorded inputs may send data to providers, incur charges or repeat external actions. Confirm the inputs and tools are safe to run again."
                : "This version runs offline using built-in operations. Replaying these inputs creates new runs with their own stored results.",
            ),
          ],
          "Start " + countText,
          async () => {
            const signature = JSON.stringify(values);
            if (pending?.signature !== signature)
              pending = {
                signature,
                key: Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) =>
                  n.toString(16).padStart(2, "0"),
                ).join(""),
              };
            const result = await post("", { ...values, request_key: pending.key });
            if (ticket === epoch) pending = null;
            return result;
          },
        );
      }
      function describe() {
        info.textContent = version()?.uses_profiles
          ? "Uses server agents. Review provider and tool access before replay."
          : version()
            ? "Uses built-in operations only."
            : "";
        update();
      }
      let named = false;
      name.oninput = () => {
        named = true;
        update();
      };
      candidate.onchange = () => {
        if (!named) name.value = defaults();
        if (pinCandidate) error.textContent = "";
        describe();
      };
      query.oninput = filters.onchange = draw;
      limits.setAttribute("role", "status");
      const footer = el("div", "rf-title rh-review", limits, review);
      area.replaceChildren(
        card(
          title("Recorded requests", tools(bulk, clear)),
          note(
            "Choose inputs in replay order. Add latest fills the remaining slots from the filtered list.",
          ),
          tools(query, filters),
          list,
          data.partial ? note("Only the latest 100 retained requests are shown.") : null,
          footer,
        ),
      );
      describe();
      draw();
    }
    async function act(fn) {
      const ticket = epoch;
      error.textContent = "";
      try {
        await fn();
      } catch (e) {
        if (ticket === epoch && e.name !== "AbortError") error.textContent = e.message;
      }
    }
    const inspectRun = (id) => act(() => host.inspect(id));

    function decision(d) {
      const active = live(d),
        ok = d.verdict === "pass";
      const details = el(
        "details",
        "rh-policy",
        el("summary", "", "Policy v" + d.policy_version),
        rules(d.policy),
      );
      const cancel = button(
        "Cancel rehearsal",
        () =>
          confirm(
            "Cancel rehearsal",
            [
              note(
                "Stop remaining candidate runs? Finished results stay available. Tool actions already taken cannot be reversed.",
              ),
            ],
            "Stop remaining runs",
            () => post("/" + d.id + "/cancel"),
          ),
        "small-button",
        "stop",
      );
      const heading = active
        ? d.finished + " of " + d.total + " runs finished"
        : ok
          ? "Every candidate request passed"
          : d.status === "completed"
            ? "Review the candidate before deployment"
            : "Incomplete comparison";
      const message = active
        ? "You can leave this page and reconnect later."
        : ok
          ? "Review changes to the output before making a deployment decision."
          : d.status === "completed"
            ? count(d.regressions, "regression") +
              " · " +
              count(d.unchanged_breaches, "existing breach", "existing breaches") +
              " · " +
              count(d.improvements, "improvement")
            : "Unavailable or cancelled results cannot count as passes.";
      const banner = el(
        "section",
        "rh-decision rh-" + d.verdict,
        icon(active ? "clock" : ok ? "check" : "alert"),
        el("div", "", el("h2", "", heading), note(message)),
        tools(details, active && write ? cancel : null),
      );
      banner.setAttribute("role", "status");
      return banner;
    }

    // Mark only the changed span between the shared prefix and suffix.
    // The comparison dialog provides the full run and node-by-node evidence.
    function output(text, other) {
      const pre = el("pre", "rh-output");
      if (text === undefined) {
        pre.textContent = "No recorded output";
        return pre;
      }
      if (text === other || other === undefined || !text) {
        pre.textContent = text || "Empty output";
        return pre;
      }
      const a = Array.from(text),
        b = Array.from(other);
      let l = 0,
        end = 0;
      while (l < a.length && a[l] === b[l]) l++;
      while (
        end < Math.min(a.length, b.length) - l &&
        a[a.length - end - 1] === b[b.length - end - 1]
      )
        end++;
      pre.append(
        a.slice(0, l).join(""),
        el("mark", "", a.slice(l, a.length - end).join("")),
        a.slice(a.length - end).join(""),
      );
      return pre;
    }

    function comparison(pair, index, pairEndpoint) {
      const a = pair.baseline,
        b = pair.candidate;
      const heading = title("Request " + (index + 1), badge(outcome(pair), changes[outcome(pair)]));
      const inspect = el(
        "section",
        "rf-card rh-card rh-evidence",
        heading,
        el("pre", "rh-input", pair.prompt ?? "Recorded input unavailable"),
      );
      const actions = tools();
      if (a.id && b.id && a.finished && b.finished)
        actions.append(
          button(
            "Compare outputs",
            () => act(() => host.compareRuns(a.id, b.id)),
            "small-button",
            "compare",
          ),
        );
      if (a.id && a.revision)
        actions.append(
          button(
            "View in monitoring",
            () => go("monitoring/" + pairEndpoint + "/" + a.id),
            "rf-link",
            "arrow",
          ),
        );
      // A valid node ID may also be an inherited JavaScript property.
      const value = (side, key) =>
        Object.hasOwn(side.outputs, key) ? side.outputs[key] : undefined;
      const keys = [...new Set([...Object.keys(a.outputs), ...Object.keys(b.outputs)])];
      keys.sort(
        (x, y) => Number(value(a, x) === value(b, x)) - Number(value(a, y) === value(b, y)),
      );
      const select = el("select", "rh-search");
      select.setAttribute("aria-label", "Final output");
      for (const key of keys)
        select.add(new Option(key + (value(a, key) !== value(b, key) ? " · Changed" : ""), key));
      const label =
        pair.output_changed == null
          ? "Output comparison unavailable"
          : pair.output_changed
            ? "Final output changed"
            : "Same final output";
      const row = el("div", "rh-outputs");
      function side(t, peer, label) {
        const summary = el(
          "div",
          "rh-observation",
          el(
            "div",
            "rf-title",
            el("strong", "", label + (t.workflow_version ? " · v" + t.workflow_version : "")),
            badge(t.verdict, t.verdict === "active" ? t.status : null),
          ),
          note(
            ms(t.duration_ms) +
              " · " +
              money(t.cost_usd) +
              (t.revision ? " · Revision " + t.revision : ""),
          ),
        );
        if (t.reasons.length) summary.append(el("p", "rh-reason", t.reasons.join(" · ")));
        if (keys.length) summary.append(output(value(t, select.value), value(peer, select.value)));
        if (t.truncated) summary.append(note("Preview shortened. Open the run for more detail."));
        if (t.id)
          summary.append(
            button("Inspect " + label.toLowerCase(), () => inspectRun(t.id), "rf-link", "right"),
          );
        return summary;
      }
      const update = () => row.replaceChildren(side(a, b, "Recorded"), side(b, a, "Candidate"));
      select.onchange = update;
      update();
      inspect.append(
        el(
          "div",
          "rf-title",
          el("strong", "rh-change", label),
          keys.length > 1 ? select : keys.length ? note(keys[0]) : null,
        ),
        row,
        actions,
      );
      return inspect;
    }
    function pairs(d, state) {
      const tabs = el("div", "rf-filters rh-filters");
      const list = el("div", "rh-list");
      const pane = el("div", "rh-stack");
      const filters = [
        ["", "All", () => true],
        ["regression", "Regressions", (p) => p.change === "regression"],
        ["improvement", "Improved", (p) => p.change === "improvement"],
        ["recurring", "Still failing", (p) => outcome(p) === "recurring"],
        ["changed", "Output changes", (p) => p.output_changed],
        ["pending", "Pending", (p) => p.change === "pending"],
        ["incomplete", "Incomplete", (p) => p.change === "incomplete"],
      ];
      function select(i, link) {
        if (link) state.auto = false;
        state.index = i;
        for (const thread of root.querySelectorAll(".rh-thread"))
          thread.classList.toggle("rh-highlight", Number(thread.dataset.pair) === i);
        for (const item of list.children)
          item.setAttribute("aria-pressed", String(Number(item.value) === i));
        pane.replaceChildren(comparison(d.pairs[i], i, d.endpoint));
        if (link) {
          history.replaceState(history.state, "", "#rehearsals/" + d.id + "/" + (i + 1));
          if (matchMedia("(max-width: 915px)").matches) pane.scrollIntoView({ block: "nearest" });
        }
      }
      function draw(key, link) {
        const test = filters.find(([k]) => k === key)[2];
        const indices = d.pairs.map((p, i) => (test(p) ? i : -1)).filter((i) => i >= 0);
        if (!indices.length) {
          draw("", link);
          return;
        }
        state.filter = key;
        for (const item of tabs.children)
          item.setAttribute("aria-pressed", String(item.value === key));
        list.replaceChildren();
        for (const i of indices) {
          const p = d.pairs[i];
          const item = button("Request " + (i + 1), () => select(i, true), "rh-row");
          item.value = i;
          item.replaceChildren(
            el("span", "rh-order", String(i + 1).padStart(2, "0")),
            el(
              "span",
              "rh-stack",
              el("strong", "rh-prompt", p.prompt ?? "Input unavailable"),
              el("small", "", changes[outcome(p)] + (p.output_changed ? " · Output changed" : "")),
            ),
            el(
              "span",
              "rh-verdicts",
              badge(p.baseline.verdict),
              icon("arrow"),
              badge(p.candidate.verdict),
            ),
          );
          list.append(item);
        }
        const preferred =
          indices.find((i) => d.pairs[i].change === "regression") ??
          indices.find((i) => d.pairs[i].change === "improvement") ??
          indices.find((i) => d.pairs[i].candidate.verdict === "breach") ??
          indices.find((i) => d.pairs[i].output_changed) ??
          indices[0];
        select(!state.auto && indices.includes(state.index) ? state.index : preferred, link);
      }
      for (const [key, label, test] of filters) {
        const n = d.pairs.filter(test).length;
        if (!n) continue;
        const tab = button(label + " (" + n + ")", () => draw(key, true), "");
        tab.value = key;
        tabs.append(tab);
      }
      for (const thread of root.querySelectorAll(".rh-thread")) {
        thread.addEventListener("click", () => {
          state.auto = false;
          state.index = Number(thread.dataset.pair);
          draw("", true);
        });
      }
      draw(state.filter, false);
      return el("div", "rh-review-grid", card(title("Request pairs"), tabs, list), pane);
    }

    function detail(d, state) {
      const ticket = epoch,
        focus = root.contains(document.activeElement) ? document.activeElement : null;
      const main = el(
        "header",
        "rf-head",
        el(
          "div",
          "rh-name",
          el("div", "rf-title", el("h1", "", d.name), verdict(d)),
          note(route(d)),
        ),
        tools(
          !live(d)
            ? button(
                "Download brief",
                () =>
                  act(async () => {
                    const file = await host.api("rehearsals/" + d.id + "/brief");
                    if (ticket === epoch)
                      download(
                        file.html,
                        "rehearsal-" + d.id.slice(0, 8) + ".html",
                        "text/html;charset=utf-8",
                      );
                  }),
                "button secondary",
                "download",
              )
            : null,
          button(
            "View candidate",
            () => go("packages/" + d.candidate_id),
            "button secondary",
            "package",
          ),
          write && d.status === "completed" && d.pairs.some((p) => p.prompt)
            ? button(
                "Create test suite",
                () => go("tests/rehearsal/" + d.id),
                "button primary",
                "flask",
              )
            : null,
        ),
      );
      const nav = el(
        "div",
        "rf-title",
        back(),
        tools(
          note(time(d.created) + " · " + d.author),
          button(
            "Refresh rehearsal",
            () => show(d.id + (state.index >= 0 ? "/" + (state.index + 1) : "")),
            "button secondary",
            "refresh",
            true,
          ),
        ),
      );
      const caption = note(
        "Each line represents one request. Both sides use the policy saved at submission. Pass rates cover assessed requests. P95 latency includes queue time. A dash means unavailable data.",
      );
      root.replaceChildren(nav, main, error, summary(d), decision(d));
      if (d.stale)
        root.append(
          el(
            "p",
            "rh-warning",
            "The endpoint revision or monitoring policy has changed. These results describe an earlier configuration.",
          ),
        );
      root.append(
        pairs(d, state),
        el(
          "div",
          "rf-title",
          caption,
          write && !live(d)
            ? button("New rehearsal", () => go("rehearsals/new/" + d.endpoint), "rf-link", "arrow")
            : null,
        ),
      );
      if (focus) {
        [...root.querySelectorAll("button")]
          .find(
            (b) =>
              b.className === focus.className &&
              b.value === focus.value &&
              b.getAttribute("aria-label") === focus.getAttribute("aria-label") &&
              b.textContent === focus.textContent,
          )
          ?.focus({ preventScroll: true });
      }
      if (!live(d)) return;
      async function poll() {
        if (ticket !== epoch) return;
        if (document.hidden || document.querySelector("dialog[open]")) {
          timer = setTimeout(poll, 1800);
          return;
        }
        try {
          const fresh = await host.api("rehearsals/" + d.id);
          if (ticket !== epoch) return;
          if (
            document.querySelector("dialog[open]") ||
            (fresh.status === d.status &&
              fresh.stale === d.stale &&
              fresh.pairs.every(
                (pair, i) =>
                  pair.candidate.status === d.pairs[i].candidate.status &&
                  pair.baseline.status === d.pairs[i].baseline.status,
              ))
          ) {
            timer = setTimeout(poll, 1500);
            return;
          }
          detail(fresh, state);
        } catch (e) {
          if (ticket === epoch && e.name !== "AbortError")
            error.textContent = e.message + " Refresh to reconnect.";
        }
      }
      timer = setTimeout(poll, 1200);
    }
    function hide() {
      epoch++;
      clearTimeout(timer);
      modal.close();
      modal.replaceChildren();
    }
    async function show(path = "") {
      hide();
      const ticket = epoch;
      error.textContent = "";
      root.replaceChildren(note("Loading rehearsals…"));
      try {
        if (!path) {
          const data = await host.api("rehearsals");
          if (ticket === epoch) index(data);
          return;
        }
        const edit =
          /^new(?:\/([a-z][a-z0-9-]{0,47})(?:\/(bp-[a-f0-9]{32}-v[1-9]\d*|[a-f0-9]{32}))?)?$/.exec(
            path,
          );
        if (edit) {
          await editor(edit[1], edit[2]);
          return;
        }
        const match = /^([a-f0-9]{32})(?:\/([1-9]\d?))?$/.exec(path);
        if (!match) throw Error("Invalid rehearsal address.");
        const d = await host.api("rehearsals/" + match[1]);
        if (ticket !== epoch) return;
        const position = match[2] ? Number(match[2]) - 1 : -1;
        if (position >= d.total) throw Error("This request is unavailable.");
        detail(d, { index: position, filter: "", auto: position < 0 });
      } catch (e) {
        if (ticket !== epoch || e.name === "AbortError") return;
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
        modal.remove();
        root.replaceChildren();
      },
    };
  }
  window.StudioRehearsals = Object.freeze({ create });
})();
