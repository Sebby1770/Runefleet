/* Deployment monitoring. The server applies checks and owns incident state. */
(() => {
  "use strict";
  const { el, icon, vector, button, download } = window.StudioUI;
  const labels = {
    pass: "Passed",
    breach: "Breach",
    active: "Active",
    cancelled: "Cancelled",
    healthy: "Healthy",
    degraded: "Degraded",
    idle: "No results",
  };
  const count = (n, word) =>
    n.toLocaleString() + " " + word + (n === 1 ? "" : word === "breach" ? "es" : "s");
  const time = (s) =>
    new Date(s * 1000).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  const percent = (n) =>
    n == null ? "—" : n.toLocaleString(undefined, { maximumFractionDigits: 2 }) + "%";
  const latency = (ms) =>
    ms == null
      ? "—"
      : ms >= 1000
        ? (ms / 1000).toFixed(2) + " s"
        : ms > 0 && ms < 1
          ? "<1 ms"
          : Math.round(ms) + " ms";
  const cost = (usd) =>
    usd == null
      ? "Unreported"
      : usd > 0 && usd < 0.000001
        ? "<$0.000001"
        : "$" + usd.toLocaleString(undefined, { maximumFractionDigits: 6 });
  const badge = (status) => el("span", "mn-badge mn-" + status, labels[status]);
  const tools = (...items) => el("div", "rf-tools", ...items);
  const small = (text) => el("p", "mn-note", text);
  const card = (...items) => el("section", "rf-card mn-card", ...items);
  const title = (text, ...items) => el("header", "rf-title", el("h2", "", text), ...items);
  const stat = (name, value) =>
    el("div", "mn-stat", el("small", "", name), el("strong", "", value));
  const sampleInfo =
    "Checks use up to 100 retained requests across revisions. Pass rate excludes active and cancelled runs. P95 uses completed runs.";
  function passRate(d) {
    const metric = stat("Pass rate", percent(d.pass_pct));
    if (d.pass_pct != null) {
      const meter = vector("svg", {
        class: "mn-meter",
        viewBox: "0 0 100 4",
        preserveAspectRatio: "none",
        "aria-hidden": true,
      });
      meter.append(vector("rect", { width: d.pass_pct, height: 4 }));
      metric.append(meter);
    }
    return metric;
  }
  const field = (name, node) => el("label", "mn-field", el("span", "", name), node);
  const endpointPath = (name) => "monitoring/" + name;
  const currentPath = () => location.hash.split("/").slice(1).join("/");
  const revision = (d) => "Revision " + d.revision + " · v" + d.workflow_version;
  const caption = (run) => "Request " + run.id.slice(0, 8) + " · " + revision(run);
  const checked = (run) => run.verdict === "pass" || run.verdict === "breach";

  // Space samples by request order. Time gaps are not proportional to wall time.
  function trend(data, select) {
    const runs = data.runs.filter((r) => checked(r) && r.duration_ms != null).reverse();
    const root = el("div", "mn-trend");
    const legend = el(
      "div",
      "mn-legend",
      el("span", "mn-ok", "Passed"),
      el("span", "mn-bad", "Breach"),
    );
    root.append(el("header", "rf-title", el("h2", "", "Request latency"), legend));
    if (!runs.length) {
      root.append(el("p", "mn-wait", "Latency will appear after a request finishes."));
      return { root, sync() {} };
    }
    const limit = data.policy.max_latency_ms;
    const peak = Math.max(1, ...runs.map((r) => r.duration_ms));
    const ceiling = Math.ceil(Math.max(peak, limit && limit <= peak * 2 ? limit : 0) * 1.15);
    const x = (i) => (runs.length === 1 ? 50 : (i * 100) / (runs.length - 1));
    const y = (ms) => 100 - (100 * ms) / ceiling;
    const svg = vector("svg", {
      viewBox: "0 0 100 100",
      preserveAspectRatio: "none",
      "aria-hidden": true,
    });
    const path = (d, cls) =>
      vector("path", { d, class: cls, "vector-effect": "non-scaling-stroke" });
    for (const tick of [0, 25, 50, 75, 100])
      svg.append(path("M0 " + tick + " H100", "mn-gridline"));
    if (limit != null && limit <= ceiling) {
      svg.append(path("M0 " + y(limit) + " H100", "mn-limit"));
      legend.append(el("span", "mn-limit-key", latency(limit) + " limit"));
    }
    const points = runs.map((r, i) => x(i) + " " + y(r.duration_ms));
    if (points.length > 1) {
      const line = "M" + points.join(" L");
      svg.append(path(line + " V100 H0 Z", "mn-area"), path(line, "mn-line"));
    }
    const cursor = path("", "mn-cursor"),
      ring = path("", "mn-ring");
    svg.append(cursor, ring);
    runs.forEach((r, i) => svg.append(path("M" + points[i] + " v0.001", "mn-dot mn-" + r.verdict)));
    const graph = el("div", "mn-graph", svg);
    const slider = el("input", "mn-slider");
    slider.type = "range";
    slider.min = "0";
    slider.max = String(runs.length - 1);
    slider.setAttribute("aria-label", "Select request by latency chart");
    slider.title = "Drag or use the arrow keys to select a request.";
    // Commit a deep link once per gesture to avoid history quotas on long drags.
    slider.oninput = () => select(runs[slider.valueAsNumber], false);
    slider.onchange = () => select(runs[slider.valueAsNumber]);
    if (runs.length > 1) graph.append(slider);
    const readout = el("div", "mn-axis");
    root.append(
      el(
        "div",
        "mn-plot",
        el("div", "mn-scale", el("span", "", latency(ceiling)), el("span", "", "0")),
        graph,
      ),
      readout,
    );
    return {
      root,
      sync(run) {
        const i = runs.indexOf(run);
        const visible = i >= 0;
        const position = visible
          ? String(i + 1) + " of " + runs.length
          : count(runs.length, "timed request");
        ring.setAttribute("d", visible ? "M" + points[i] + " v0.001" : "");
        cursor.setAttribute("d", visible ? "M" + x(i) + " 0 V100" : "");
        if (visible) {
          slider.value = String(i);
          slider.setAttribute(
            "aria-valuetext",
            position + ", " + latency(run.duration_ms) + ", " + labels[run.verdict],
          );
        }
        const summary = visible ? position + " · " + latency(run.duration_ms) : position;
        readout.replaceChildren(
          el("span", "", "Oldest"),
          el("strong", "", summary),
          el("span", "", "Latest"),
        );
      },
    };
  }

  // Every band represents requests with the same pair of verdicts. Stack the
  // unchanged requests at the edges so that only the changed bands cross.
  function transitions(report) {
    const { current, draft, new_breaches: added, cleared } = report;
    const total = current.passed + current.breached;
    const svg = vector("svg", {
      viewBox: "0 0 250 100",
      preserveAspectRatio: "none",
      "aria-hidden": true,
    });
    const position = (n) => (100 * n) / total;
    function band(start, end, size, color) {
      if (!size) return;
      const from = position(start),
        to = position(end);
      const bottom = position(start + size),
        base = position(end + size);
      svg.append(
        vector("path", {
          d: `M5 ${from} C115 ${from} 135 ${to} 245 ${to} V${base} C135 ${base} 115 ${bottom} 5 ${bottom}Z`,
          fill: color,
        }),
      );
    }
    const stable = current.passed - added;
    band(0, 0, stable, "#54dec03b");
    band(current.passed + cleared, draft.passed + added, current.breached - cleared, "#f387a24d");
    band(current.passed, stable, cleared, "#4ce1bbcc");
    band(stable, draft.passed, added, "#ff829fc9");
    for (const [x, height] of [
      [0, position(current.passed)],
      [245, position(draft.passed)],
    ]) {
      svg.append(
        vector("rect", { x, y: 0, width: 5, height, fill: "#74efd3" }),
        vector("rect", { x, y: height, width: 5, height: 100 - height, fill: "#ff97af" }),
      );
    }
    return svg;
  }

  function comparison(current, report) {
    function score(label, stats) {
      return el(
        "div",
        "mn-score",
        el("span", "", label),
        el("strong", "", percent(stats?.pass_pct)),
        stats ? el("span", "", stats.passed + " passed") : el("span", "mn-wait", "Awaiting"),
        stats ? el("span", "", count(stats.breached, "breach")) : el("span", "mn-wait", "preview"),
      );
    }
    const chart =
      report && current.pass_pct != null
        ? transitions(report)
        : el("div", "mn-no-chart", icon("arrow"));
    return el(
      "section",
      "mn-comparison",
      el("div", "mn-scale", score("Current", current), chart, score("Draft", report?.draft)),
      el(
        "p",
        "",
        current.pass_pct == null
          ? "No requests to assess yet."
          : count(current.passed + current.breached, "request") +
              " assessed · " +
              (report ? "Same inputs and outputs" : "Current checks only"),
      ),
    );
  }

  function impact(report, host) {
    const result = el("section", "mn-impact", comparison(report.current, report));
    const filters = el("div", "mn-filters");
    const list = el("div", "mn-changes");
    const names = {
      new_breach: "New breach",
      cleared: "Cleared",
      changed_reasons: "Reasons changed",
      unchanged: "Unchanged",
    };
    const options = [
      ["new_breach", "New breaches", report.new_breaches],
      ["cleared", "Cleared", report.cleared],
      ["changed_reasons", "Reasons changed", report.changed_reasons],
      ["all", "All", report.current.total],
    ];
    function row(run) {
      const inspect = button(
        "Inspect run",
        async () => {
          problem.textContent = "";
          inspect.disabled = true;
          try {
            await host.inspect(run.id);
          } catch (err) {
            if (err.name !== "AbortError") problem.textContent = err.message;
          } finally {
            inspect.disabled = false;
          }
        },
        "small-button",
        "history",
      );
      const problem = el("p", "rf-alert");
      problem.setAttribute("role", "alert");
      const reason = (name, verdict, reasons) =>
        el(
          "div",
          "mn-impact-reason",
          el("strong", "", name),
          el("span", "", reasons.length ? reasons.join(" · ") : labels[verdict]),
        );
      return el(
        "details",
        "mn-change",
        el(
          "summary",
          "",
          el(
            "span",
            "",
            el("strong", "", run.id.slice(0, 8)),
            el("span", "", " · v" + run.workflow_version),
          ),
          el("span", "mn-transition", badge(run.verdict), icon("arrow"), badge(run.draft_verdict)),
          icon("plus"),
        ),
        el(
          "div",
          "mn-difference",
          small(names[run.change] + " · " + time(run.started)),
          reason("Current", run.verdict, run.reasons),
          reason("Draft", run.draft_verdict, run.draft_reasons),
          small(
            revision(run) +
              " · " +
              latency(run.duration_ms) +
              " · " +
              cost(run.cost_usd) +
              (run.triage ? " · Currently " + run.triage : ""),
          ),
          inspect,
          problem,
        ),
      );
    }
    function select(key) {
      filters
        .querySelectorAll("button")
        .forEach((b, i) => b.setAttribute("aria-pressed", String(options[i][0] === key)));
      const runs = report.runs.filter((r) => key === "all" || key === r.change);
      list.replaceChildren(...runs.map(row));
      list.scrollTop = 0;
      if (runs.length && key !== "all") list.firstChild.open = true;
    }
    for (const [key, title, n] of options) {
      const tab = button(title + " · " + n, () => select(key), "");
      tab.disabled = !n;
      filters.append(tab);
    }
    if (report.current.total) {
      result.append(filters, list);
      select(options.find((o) => o[2])[0]);
    }
    result.append(
      small(
        (report.partial ? "Latest 100 requests" : "Sample") +
          " at " +
          time(report.as_of) +
          ". Active and cancelled requests are excluded from pass rates.",
      ),
    );
    return result;
  }

  function create(host) {
    const root = document.querySelector('[data-panel="monitoring"]');
    const canWrite = host.canOperate();
    const dialog = el("dialog", "mn-dialog");
    document.body.append(dialog);
    const error = el("p", "rf-alert");
    error.setAttribute("role", "alert");
    let generation = 0;
    const go = host.selectView;
    const back = () => button("All endpoints", () => go("monitoring"), "rf-link mn-back", "back");
    const refresh = (cb) => button("Refresh monitoring", cb, "button secondary", "refresh", true);

    function policySummary(policy) {
      const rule = (text) => el("li", "", icon("check"), el("span", "", text));
      return el(
        "ul",
        "mn-rules",
        rule("Execution must succeed"),
        policy.require_output ? rule("Every final output must contain text") : null,
        policy.required_text ? rule("Include “" + policy.required_text + "”") : null,
        policy.forbidden_text ? rule("Exclude “" + policy.forbidden_text + "”") : null,
        policy.max_latency_ms != null
          ? rule("Latency at most " + policy.max_latency_ms.toLocaleString() + " ms")
          : null,
        policy.max_cost_usd != null
          ? rule("Reported cost at most " + cost(policy.max_cost_usd))
          : null,
      );
    }

    function policyEditor(data, form, problem, submit) {
      const p = data.policy;
      function input(value) {
        const node = el("input", "");
        node.value = value ?? "";
        node.maxLength = 160;
        return node;
      }
      const required = input(p.required_text),
        forbidden = input(p.forbidden_text);
      const checkbox = el("input", "");
      checkbox.type = "checkbox";
      checkbox.checked = p.require_output;
      const duration = input(p.max_latency_ms),
        spend = input(p.max_cost_usd);
      Object.assign(duration, {
        type: "number",
        min: "1",
        max: "86400000",
        step: "1",
        placeholder: "No limit",
      });
      Object.assign(spend, {
        type: "number",
        min: "0",
        max: "1000000",
        step: "any",
        placeholder: "No limit",
      });
      spend.oninput = () =>
        spend.setCustomValidity(
          spend.value && spend.valueAsNumber === 0
            ? "Set a positive cost or clear this field."
            : "",
        );
      const payload = () => ({
        base_version: p.version,
        require_output: checkbox.checked,
        required_text: required.value.trim(),
        forbidden_text: forbidden.value.trim(),
        max_latency_ms: duration.value ? duration.valueAsNumber : null,
        max_cost_usd: spend.value ? spend.valueAsNumber : null,
      });
      const status = el(
        "span",
        "mn-note",
        "Preview leaves the live policy and incident unchanged.",
      );
      status.setAttribute("role", "status");
      const results = el("div", "mn-preview-results");
      function resetResults() {
        results.replaceChildren(
          comparison(data),
          small(
            "Check this draft against up to 100 retained requests across revisions. No agents run.",
          ),
        );
      }
      resetResults();
      let ticket = 0;
      const preview = button(
        "Preview impact",
        async () => {
          if (!form.reportValidity()) return;
          const request = ++ticket;
          preview.disabled = true;
          submit.disabled = true;
          problem.textContent = "";
          status.textContent = "Checking recorded requests…";
          try {
            const result = await host.api("health/" + data.name + "/preview", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(payload()),
            });
            if (request !== ticket || !dialog.open || !form.isConnected) return;
            status.textContent =
              "Read-only preview · " +
              count(result.draft.breached, "breach") +
              " under draft checks.";
            results.replaceChildren(impact(result, host));
            results.scrollIntoView({ block: "nearest" });
          } catch (err) {
            if (
              request !== ticket ||
              !dialog.open ||
              !form.isConnected ||
              err.name === "AbortError"
            )
              return;
            resetResults();
            status.textContent = "Preview unavailable.";
            problem.textContent = err.message;
          } finally {
            if (request === ticket) preview.disabled = submit.disabled = false;
          }
        },
        "button secondary",
        "pulse",
      );
      // Enter in a rule field should never publish a draft or reset triage.
      form.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.isComposing && event.target.tagName === "INPUT") {
          event.preventDefault();
          preview.click();
        }
      });
      form.addEventListener("input", () => {
        ticket++;
        resetResults();
        status.textContent = "Draft changed. Preview to see the latest impact.";
        problem.textContent = "";
        preview.disabled = submit.disabled = false;
      });
      const reset = button(
        "Reset draft",
        () => {
          checkbox.checked = p.require_output;
          required.value = p.required_text;
          forbidden.value = p.forbidden_text;
          duration.value = p.max_latency_ms ?? "";
          spend.value = p.max_cost_usd ?? "";
          spend.dispatchEvent(new Event("input", { bubbles: true }));
          status.textContent = "Draft reset to the checks shown when you opened this form.";
        },
        "rf-link",
        "undo",
      );
      const draft = el(
        "div",
        "mn-draft",
        el(
          "header",
          "",
          el("h3", "", p.version ? "Policy v" + p.version : "Default policy"),
          reset,
        ),
        el("label", "mn-checkbox", checkbox, "Require every final output"),
        field("Required text", required),
        field("Forbidden text", forbidden),
        small("A match in any final output counts. Matching ignores case."),
        el(
          "div",
          "mn-pair",
          field("Latency limit (ms)", duration),
          field("Cost limit (USD)", spend),
        ),
        small("A cost limit flags missing cost reports. Failed runs always count as breaches."),
        el(
          "p",
          "mn-warning",
          canWrite
            ? "Saving resets incident triage and checks the latest sample, which can change after preview."
            : "Read-only access. You can test different checks without saving them.",
        ),
      );
      const pane = el(
        "section",
        "mn-preview",
        el("header", "", el("h3", "", "Policy impact"), preview),
        status,
        results,
      );
      form.append(el("div", "mn-workbench", draft, pane));
      return { payload, preview, reset };
    }

    function editor(data, action) {
      const epoch = generation;
      const policy = action === "policy";
      const ack = action === "acknowledge";
      dialog.classList.toggle("mn-policy", policy);
      const heading = policy
        ? canWrite
          ? "Edit checks"
          : "Try checks"
        : ack
          ? "Acknowledge incident"
          : "Resolve incident";
      const submit = el(
        "button",
        "button primary",
        policy ? "Save checks" : ack ? "Confirm acknowledgement" : "Confirm resolution",
      );
      const cancel = button(canWrite ? "Cancel" : "Close", () => dialog.close());
      const problem = el("p", "rf-alert");
      problem.setAttribute("role", "alert");
      const form = el("form", "", el("h2", "", heading), small(data.name + " · " + revision(data)));
      let payload, preview, reset;
      if (policy) {
        ({ payload, preview, reset } = policyEditor(data, form, problem, submit));
      } else {
        const note = el("textarea", "");
        note.maxLength = 500;
        note.required = !ack;
        note.placeholder = ack ? "Optional handoff note" : "Describe the fix or decision";
        note.oninput = () =>
          note.setCustomValidity(!ack && !note.value.trim() ? "Describe the resolution." : "");
        form.append(
          el(
            "p",
            "mn-warning",
            ack
              ? "Record that you are investigating " + count(data.incident.count, "breach") + "."
              : "Close this incident for all current breaches. Future breaches will open a new incident. Past check results stay visible.",
          ),
          field("Incident note", note),
        );
        payload = () => ({ token: data.incident.token, action, note: note.value.trim() });
      }
      form.append(problem, el("div", "dialog-actions", cancel, canWrite ? submit : null));
      form.onsubmit = async (event) => {
        event.preventDefault();
        if (submit.disabled) return;
        if (!canWrite) {
          preview.click();
          return;
        }
        problem.textContent = "";
        cancel.disabled = submit.disabled = true;
        if (preview) {
          preview.disabled = reset.disabled = true;
          for (const input of form.querySelectorAll("input")) input.disabled = true;
        }
        try {
          await host.api("health/" + data.name + (policy ? "/policy" : "/triage"), {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload()),
          });
          if (generation === epoch) {
            dialog.close();
            if (policy) window.history.replaceState(null, "", "#" + endpointPath(data.name));
            show(currentPath());
          }
        } catch (err) {
          if (epoch === generation && err.name !== "AbortError") problem.textContent = err.message;
        } finally {
          cancel.disabled = submit.disabled = false;
          if (preview) {
            preview.disabled = reset.disabled = false;
            for (const input of form.querySelectorAll("input")) input.disabled = false;
          }
        }
      };
      dialog.oncancel = (event) => {
        if (cancel.disabled) event.preventDefault();
      };
      dialog.setAttribute("aria-label", heading);
      dialog.replaceChildren(form);
      dialog.showModal();
    }

    function index(data) {
      const { endpoints } = data;
      const ticket = generation;
      const report = button(
        "Download status report",
        async () => {
          if (report.disabled) return;
          report.disabled = true;
          error.textContent = "";
          try {
            const file = await host.api("status-report");
            if (generation === ticket)
              download(file.html, "runefleet-status.html", "text/html;charset=utf-8");
          } catch (e) {
            if (generation === ticket && e.name !== "AbortError") error.textContent = e.message;
          } finally {
            report.disabled = false;
          }
        },
        "button primary",
        "download",
      );
      const list = card(title("Endpoint health", small("Checked " + time(data.as_of))));
      const heading = el(
        "header",
        "rf-head",
        el("h1", "", "Monitoring"),
        tools(
          refresh(() => show()),
          button("Deployments", () => go("deployments"), "button secondary", "deploy"),
          report,
        ),
      );
      if (!endpoints.length) {
        root.replaceChildren(
          heading,
          error,
          card(
            el(
              "div",
              "mn-empty",
              el("span", "rf-emblem", icon("pulse")),
              el("h2", "", "Monitor deployed workflows"),
              small(
                "Deploy a passing workflow and send its first request. Check the output, latency and cost here.",
              ),
              button("Open deployments", () => go("deployments"), "button primary", "deploy"),
            ),
          ),
        );
        return;
      }
      function draw(status) {
        const visible = endpoints.filter((d) => !status || d.health === status);
        list.querySelectorAll(".mn-endpoint,.mn-none").forEach((n) => n.remove());
        for (const b of tabs.children) b.setAttribute("aria-pressed", b.value === status);
        if (!visible.length) list.append(el("p", "mn-none", "No endpoints in this group."));
        for (const d of visible) {
          const open = button(d.name, () => go(endpointPath(d.name)), "mn-endpoint");
          const incident = d.incident;
          open.replaceChildren(
            el(
              "span",
              "mn-name",
              el("strong", "", d.name),
              el(
                "small",
                "",
                d.workflow_name + " · v" + d.workflow_version + (d.paused ? " · Paused" : ""),
              ),
            ),
            el(
              "span",
              "mn-result",
              badge(d.health),
              incident
                ? el(
                    "small",
                    "",
                    count(incident.count, "breach") +
                      (incident.status === "acknowledged" ? " · Acknowledged" : " · Open"),
                  )
                : null,
            ),
            stat("Requests", d.total),
            passRate(d),
            stat("P95 latency", latency(d.p95_ms)),
            icon("right"),
          );
          list.append(open);
        }
      }
      const tabs = el("div", "mn-tabs");
      for (const [key, label] of [
        ["", "All"],
        ["degraded", "Degraded"],
        ["healthy", "Healthy"],
        ["idle", "No results"],
      ]) {
        const n = endpoints.filter((d) => !key || d.health === key).length;
        const tab = button(label + " (" + n + ")", () => draw(key), "");
        tab.value = key;
        tabs.append(tab);
      }
      list.append(small(sampleInfo), tabs);
      draw("");
      const incidents = endpoints
        .filter((d) => d.incident)
        .sort((a, b) => b.incident.updated - a.incident.updated);
      const urgent = incidents.length
        ? card(
            title("Incidents", el("span", "mn-badge mn-breach", incidents.length + " unresolved")),
            ...incidents.map((d) => {
              const b = button(d.name, () => go(endpointPath(d.name)), "mn-incident-row");
              b.replaceChildren(
                icon("pulse"),
                el(
                  "span",
                  "",
                  el("strong", "", d.name),
                  el(
                    "small",
                    "",
                    (d.incident.acknowledged_by
                      ? "Acknowledged by " + d.incident.acknowledged_by
                      : "Open") +
                      " · " +
                      d.incident.reasons.join(" · "),
                  ),
                ),
                el("small", "", time(d.incident.updated)),
                icon("right"),
              );
              return b;
            }),
          )
        : null;
      root.replaceChildren(heading, error, ...(urgent ? [urgent] : []), list);
      if (data.partial)
        root.append(
          small(
            "Showing the first " +
              count(endpoints.length, "endpoint") +
              " by name. Open a deployment to review its checks.",
          ),
        );
    }

    function detail(data, runId) {
      const { incident, runs, policy, name } = data;
      const epoch = generation;
      const latest = runs.find((r) => r.id === incident?.latest_run_id);
      const requested = runs.find((r) => r.id === runId);
      const inspect = card();
      const stats = el(
        "section",
        "mn-dark",
        el(
          "div",
          "mn-stats",
          stat("Requests", data.total),
          stat("Pass rate", percent(data.pass_pct)),
          stat("Breaches", data.breached),
          stat("P95 latency", latency(data.p95_ms)),
        ),
      );
      const plot = trend(data, select);
      stats.append(plot.root);
      let chosen,
        tab = "Requests",
        filter = "All";
      const rows = el("div", "mn-rows");
      const tabs = el("div", "mn-tabs");
      function runAction(text, action, cls, symbol) {
        return button(
          text,
          async (e) => {
            const b = e.currentTarget;
            b.disabled = true;
            try {
              await action();
            } catch (err) {
              if (generation === epoch && err.name !== "AbortError")
                error.textContent = err.message;
            } finally {
              b.disabled = false;
            }
          },
          cls,
          symbol,
        );
      }
      function select(run, remember = true) {
        chosen = run;
        if (!run) {
          inspect.replaceChildren(
            title("Request details"),
            small("Send a request from the deployment or schedule one to see results here."),
          );
          return;
        }
        if (remember)
          window.history.replaceState(null, "", "#" + endpointPath(name) + "/" + run.id);
        plot.sync(run);
        for (const row of rows.querySelectorAll("[data-sample]"))
          row.setAttribute("aria-pressed", row.dataset.sample === run.id);
        const prior = runs.slice(runs.indexOf(run) + 1).find((r) => r.verdict === "pass");
        const info = el("div", "mn-evidence");
        info.setAttribute("aria-live", "polite");
        info.append(
          el("strong", "", caption(run)),
          small(time(run.started) + " · " + run.status),
          small(
            latency(run.duration_ms) +
              " · " +
              (run.cost_usd == null ? "Cost unreported" : cost(run.cost_usd)),
          ),
        );
        if (run.triage) info.append(small("Incident " + run.triage));
        if (run.schedule_id)
          info.append(
            button(
              "Scheduled run " + run.schedule_number,
              () => go("schedules/" + run.schedule_id),
              "rf-link mn-back",
              "calendar",
            ),
          );
        const reason = run.reasons.length
          ? el("ul", "mn-reasons", ...run.reasons.map((r) => el("li", "", r)))
          : small(
              run.verdict === "pass"
                ? "This request passed every current check."
                : run.verdict === "cancelled"
                  ? "Checks skip cancelled requests."
                  : "Checks will run when this request finishes.",
            );
        inspect.replaceChildren(
          title("Selected request", badge(run.verdict)),
          info,
          reason,
          tools(
            runAction("Inspect run", () => host.inspect(run.id), "small-button", "history"),
            canWrite && run.status === "completed"
              ? button("Create test", () => go("tests/capture/" + run.id), "small-button", "flask")
              : null,
            checked(run) && prior
              ? runAction(
                  "Compare with passing run",
                  () => host.compareRuns(prior.id, run.id),
                  "rf-link mn-back",
                  "compare",
                )
              : null,
          ),
        );
      }

      function requests() {
        const filters = el("div", "mn-filter");
        const body = el("div", "mn-list");
        const showRequests = (mode) => {
          filter = mode;
          for (const b of filters.children)
            b.setAttribute("aria-pressed", b.textContent === filter);
          const list = runs.filter(
            (r) =>
              filter === "All" ||
              (filter === "Breaches" ? r.verdict === "breach" : r.verdict === "pass"),
          );
          body.replaceChildren();
          if (!list.length) body.append(el("p", "mn-none", "No matching requests."));
          for (const run of list) {
            const row = button(
              caption(run),
              () => {
                select(run);
                if (
                  inspect.getBoundingClientRect().bottom < 0 ||
                  matchMedia("(max-width: 760px)").matches
                )
                  inspect.scrollIntoView({ block: "nearest" });
              },
              "mn-row",
            );
            row.dataset.sample = run.id;
            row.setAttribute("aria-pressed", chosen?.id === run.id);
            row.replaceChildren(
              el(
                "span",
                "",
                el("strong", "", run.id.slice(0, 8)),
                el("small", "", time(run.started)),
              ),
              el("span", "", revision(run)),
              badge(run.verdict),
              el("span", "", latency(run.duration_ms)),
            );
            body.append(row);
          }
        };
        for (const mode of ["All", "Breaches", "Passed"])
          filters.append(button(mode, () => showRequests(mode), ""));
        showRequests(filter);
        rows.append(filters, body);
      }

      function showTab(next) {
        tab = next;
        for (const b of tabs.children) b.setAttribute("aria-pressed", b.textContent === tab);
        rows.replaceChildren();
        if (tab === "Requests") requests();
        if (tab === "Revisions") {
          for (const revisionData of data.revisions)
            rows.append(
              el(
                "div",
                "mn-revision",
                stat(revision(revisionData), count(revisionData.total, "request")),
                passRate(revisionData),
                stat("Breaches", revisionData.breached),
                stat("P95", latency(revisionData.p95_ms)),
              ),
            );
          if (!data.revisions.length)
            rows.append(el("p", "mn-none", "No revisions with retained requests."));
        }
        if (tab === "Activity") {
          rows.append(el("h3", "", "Incident history"));
          if (!data.history.length) rows.append(small("No actions recorded."));
          for (const action of data.history) {
            const recorded = runs.find((r) => r.id === action.latest_run_id);
            rows.append(
              el(
                "article",
                "mn-log",
                el(
                  "strong",
                  "",
                  action.author +
                    (action.action === "resolve" ? " resolved " : " acknowledged ") +
                    count(action.count, "breach"),
                ),
                small(time(action.created) + " · Policy v" + action.policy_version),
                action.note ? el("p", "", action.note) : null,
                recorded
                  ? button(
                      "Show request",
                      () => {
                        select(recorded);
                        inspect.scrollIntoView({ block: "nearest" });
                      },
                      "rf-link",
                      "arrow",
                    )
                  : null,
              ),
            );
          }
          rows.append(el("h3", "", "Policy history"));
          if (!data.policies.length) rows.append(small("Using the default checks."));
          for (const p of data.policies)
            rows.append(
              el(
                "details",
                "mn-log",
                el(
                  "summary",
                  "",
                  p.version
                    ? "v" + p.version + " · " + p.author + " · " + time(p.created)
                    : "Default checks",
                ),
                policySummary(p),
              ),
            );
        }
      }
      for (const name of ["Requests", "Revisions", "Activity"])
        tabs.append(button(name, () => showTab(name), ""));
      select(requested || latest || runs[0], false);
      showTab(tab);
      const investigate = [];
      if (incident) {
        const ack = incident.status === "acknowledged";
        investigate.push(
          el(
            "section",
            "mn-issue",
            el("span", "mn-emblem", icon("alert")),
            el(
              "div",
              "",
              el("h2", "", ack ? "Acknowledged by " + incident.acknowledged_by : "Open incident"),
              el("p", "", count(incident.count, "breach") + " · Since " + time(incident.opened)),
              el("p", "", incident.reasons.join(" · ")),
            ),
            tools(
              latest ? button("Latest breach", () => select(latest), "small-button") : null,
              canWrite && !ack
                ? button("Acknowledge", () => editor(data, "acknowledge"), "small-button")
                : null,
              canWrite
                ? button("Resolve incident", () => editor(data, "resolve"), "small-button", "check")
                : null,
            ),
          ),
        );
      }
      if (runId && !requested)
        error.textContent =
          "That request is outside the retained sample. Showing the most recent evidence.";
      const edit = () => editor(data, "policy");
      const checks = card(
        title(
          "Current checks",
          el("small", "", policy.version ? "Policy v" + policy.version : "Default"),
        ),
        policySummary(policy),
        small(
          "Results reflect the current policy across revisions. Resolved breaches remain in the pass rate.",
        ),
        small("Checked " + time(data.as_of)),
      );
      root.replaceChildren(
        back(),
        el(
          "header",
          "rf-head",
          el(
            "div",
            "mn-identity",
            tools(el("h1", "", name), badge(data.health)),
            small(data.workflow_name + " · " + revision(data) + (data.paused ? " · Paused" : "")),
          ),
          tools(
            refresh(() => show(currentPath())),
            button(
              "View deployment",
              () => go("deployments/" + name),
              "button secondary",
              "deploy",
            ),
            canWrite
              ? button(
                  "Schedule run",
                  () => go("schedules/new/" + name),
                  "button secondary",
                  "calendar",
                )
              : null,
            canWrite
              ? button(
                  "Rehearse version",
                  () => go("rehearsals/new/" + name),
                  "button secondary",
                  "rehearsal",
                )
              : null,
            button(canWrite ? "Edit checks" : "Try checks", edit, "button primary", "settings"),
          ),
        ),
        error,
        ...investigate,
        el("div", "mn-columns", stats, inspect),
        el("div", "mn-columns mn-lower", card(tabs, rows), checks),
        small((data.partial ? "Showing a limited sample of requests. " : "") + sampleInfo),
      );
    }

    function hide() {
      generation++;
      dialog.close();
      dialog.replaceChildren();
    }
    async function show(path = "") {
      hide();
      const epoch = generation;
      error.textContent = "";
      root.replaceChildren(small("Loading monitoring…"));
      try {
        const match = /^([a-z][a-z0-9]*(?:-[a-z0-9]+)*)(?:\/([0-9a-f]{32}))?$/.exec(path);
        if (path && !match) throw Error("Invalid monitoring address.");
        const data = await host.api("health" + (path ? "/" + match[1] : ""));
        if (epoch !== generation) return;
        if (path) detail(data, match[2]);
        else index(data);
      } catch (err) {
        if (epoch !== generation || err.name === "AbortError") return;
        error.textContent = err.message;
        root.replaceChildren(back(), error, tools(button("Retry", () => show(path))));
      }
    }
    return {
      show,
      hide,
      destroy() {
        hide();
        dialog.remove();
        root.replaceChildren();
      },
    };
  }
  window.StudioMonitoring = Object.freeze({ create });
})();
