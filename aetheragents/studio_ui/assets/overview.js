/* The overview uses the same definitions, runs and permissions as Builder. */
(() => {
  "use strict";
  const { el, button, icon, vector } = window.StudioUI;
  const duration = (seconds) =>
    seconds == null
      ? "—"
      : seconds < 1
        ? Math.round(seconds * 1000) + " ms"
        : seconds.toFixed(2) + " s";

  function map(flow, edit) {
    const { points, w, h, width, height } = window.WorkflowCanvas.layout(flow.nodes, false);
    const holder = el("div", "rf-map");
    holder.setAttribute("role", "group");
    holder.setAttribute("aria-label", "Open an agent in Builder");
    const screen = el("div", "rf-plane");
    holder.append(screen);
    // Use the editor's topological ranks. Wide graphs scroll instead of shrinking controls.
    const columns = Math.round((width - w) / 265) + 1;
    const rows = Math.round((height - h) / 133) + 1;
    screen.style.minWidth = columns * 96 + "px";
    screen.style.height = Math.max(236, rows * 81) + "px";
    const pos = (id) => {
      const p = points.get(id);
      return {
        x: columns === 1 ? 50 : (100 * (p.x + w / 2)) / width,
        y: rows === 1 ? 46 : (94 * (p.y + h / 2)) / height,
      };
    };
    const lines = vector("svg", {
      viewBox: "0 0 100 100",
      preserveAspectRatio: "none",
      "aria-hidden": true,
    });
    screen.append(lines);
    for (const node of flow.nodes) {
      const { x, y } = pos(node.id);
      for (const id of node.depends_on) {
        const a = pos(id),
          mid = (a.x + x) / 2;
        const d =
          "M" + a.x + " " + a.y + " C" + mid + " " + a.y + " " + mid + " " + y + " " + x + " " + y;
        for (const cls of ["rf-wire", "rf-flow"])
          lines.append(
            vector("path", {
              d,
              class: cls,
              pathLength: 100,
              "vector-effect": "non-scaling-stroke",
            }),
          );
      }
      const b = button(node.name, () => edit(node.id), "rf-node rf-" + node.operation);
      b.title = node.name + " · Open in Builder";
      b.setAttribute("aria-label", "Edit " + node.name + " in Builder");
      b.style.left = x + "%";
      b.style.top = y + "%";
      b.replaceChildren(el("span", "", icon(node.operation)), el("strong", "", node.name));
      screen.append(b);
    }
    return holder;
  }

  function create(host) {
    const root = document.querySelector('[data-panel="home"]');
    const go = host.selectView;
    let generation = 0,
      timer,
      selected,
      flows,
      current,
      filter = "All";
    const hero = el("section", "rf-hero");
    const stats = el("section", "rf-stats");
    const operations = el("section", "rf-operations rf-card");
    operations.setAttribute("aria-label", "Endpoint checks and schedules");
    const notice = el("div", "rf-notice");
    const recent = el("section", "rf-card rf-activity");
    const traffic = el("section", "rf-card rf-lab");
    const trials = el("section", "rf-card rf-lab");
    const launches = el("section", "rf-card rf-lab rf-promotion");
    let inspection = 0;
    const guide = el("section", "rf-card rf-guide");
    const warning = el("p", "rf-alert");
    warning.setAttribute("role", "status");
    const refresh = button("Refresh overview", load, "button secondary", "refresh", true);
    const batchPath = () =>
      "batches/new/" + (current.id || "starter-" + host.starters.indexOf(current));
    const batch = button("Run batch", () => go(batchPath()), "button secondary", "combine");
    const add = button("New workflow", host.create, "button primary", "plus");
    const saved = () => host.library();
    let insights, deployments, runs, batches;

    function choose(flow) {
      if (current !== flow) launches.replaceChildren();
      current = flow;
      selected = flow.blueprint_id || flow.name;
      const picker = el("select", "");
      picker.setAttribute("aria-label", "Preview workflow");
      for (const [title, items] of [
        ["Saved workflows", saved()],
        ["Starters", host.starters],
      ]) {
        if (!items.length) continue;
        const group = el("optgroup");
        group.label = title;
        for (const f of items)
          group.append(
            new Option(
              f.name + (f.id ? " · v" + f.version : ""),
              flows.indexOf(f),
              false,
              flow === f,
            ),
          );
        picker.append(group);
      }
      picker.onchange = () => {
        choose(flows[Number(picker.value)]);
        hero.querySelector("select").focus();
      };
      const open = (action, stage) => host.open(flow, action, stage);
      const type = flow.id ? "Saved workflow  ·  v" + flow.version : "Starter workflow";
      const live = flow.nodes.some((n) => n.operation === "agent");
      hero.replaceChildren(
        el(
          "div",
          "rf-feature",
          el("p", "rf-eyebrow", icon("arrange"), type),
          el("label", "rf-choice", el("span", "", flow.name), icon("down"), picker),
          el("p", "rf-desc", flow.description || "Explore each stage in the workflow builder."),
          el(
            "p",
            "rf-meta",
            flow.nodes.length + (flow.nodes.length === 1 ? " agent" : " agents"),
            el("i"),
            live ? "Uses server agents" : "Runs offline",
          ),
          el(
            "div",
            "rf-tools",
            host.canOperate()
              ? button(
                  flow.id ? "Run workflow" : "Save & run",
                  () => open("run"),
                  "button rf-white",
                  "run",
                )
              : null,
            button("Open builder", () => open("edit"), "button rf-glass", "builder"),
          ),
        ),
        map(flow, (id) => open("edit", id)),
      );
      batch.hidden = !host.canOperate();
      drawGuide();
      if (!runs?.length) drawRecent();
    }

    // Limit the overview to the two most recent distinct alternatives for this workflow.
    // Only the server can determine whether each report is currently promotable.
    async function drawLaunches(flow) {
      const ticket = ++inspection;
      const endpoints =
        deployments?.deployments.filter(
          (d) => flow.blueprint_id && d.blueprint_id === flow.blueprint_id,
        ) || [];
      const d = endpoints.find((item) =>
        deployments.candidates.some(
          (c) => c.suite_id === item.suite_id && c.report_id !== item.report_id,
        ),
      );
      if (!d) {
        launches.replaceChildren();
        return;
      }
      const route = "launches/" + d.name;
      const candidates = deployments.candidates
        .filter((c) => c.suite_id === d.suite_id && c.report_id !== d.report_id)
        .sort((a, b) => b.tested_at - a.tested_at)
        .filter((c, i, all) => all.findIndex((x) => x.workflow_id === c.workflow_id) === i)
        .slice(0, 2);
      const results = await Promise.allSettled(
        candidates.map((c) => host.api(route + "/preflight/" + c.report_id)),
      );
      if (ticket !== inspection) return;
      const rows = results.map(({ value: plan }, i) => {
        const c = candidates[i];
        const valid = plan && plan.deployment.revision === d.revision;
        const status = valid ? plan.verdict : "unknown";
        const [label, color] = {
          ready: ["Ready", "pass"],
          blocked: ["Blocked", "hold"],
          review: ["Review", "pending"],
          unknown: ["Recheck", "pending"],
        }[status];
        const item = button(label, () => go(route + "/" + c.report_id), "rf-step");
        const job = valid && plan.rehearsal;
        const summary =
          job && !job.stale
            ? job.candidate.passed + "/" + job.total + " requests passed"
            : valid
              ? c.passed + "/" + c.total + " cases passed"
              : "Open for current checks";
        item.replaceChildren(
          el("span", "rf-emblem", icon("launch")),
          el(
            "span",
            "",
            el("strong", "", "Version " + c.workflow_version),
            el("small", "", summary),
          ),
          el("span", "rf-result rf-result-" + color, label),
          icon("right"),
        );
        return item;
      });
      launches.replaceChildren(
        el(
          "header",
          "rf-title",
          el("h2", "", "Launch control"),
          button("View all", () => go("launches"), "rf-link", "arrow"),
        ),
        button(
          d.name + " · v" + d.workflow_version + (d.paused ? " paused" : " live"),
          () => go(route),
          "rf-link",
          "signal",
        ),
        ...rows,
      );
    }

    function drawGuide() {
      drawLaunches(current);
      const flow = current;
      const candidates = deployments?.candidates.filter((c) => c.workflow_id === flow.id) || [];
      const deployed = deployments?.deployments.find((d) => d.workflow_id === flow.id);
      const candidate = candidates[0];
      const step = (label, hint, symbol, click) => {
        const item = button(label, click, "rf-step");
        item.replaceChildren(
          el("span", "rf-emblem", icon(symbol)),
          el("span", "", el("strong", "", label), el("small", "", hint)),
          icon("right"),
        );
        return item;
      };
      const test = () => (flow.id ? go("tests/" + flow.id) : host.open(flow, "test"));
      guide.replaceChildren(
        el("header", "rf-title", el("h2", "", "Next steps")),
        host.regression
          ? step("Explore the regression", "See why v2 kept duplicate actions", "history", () =>
              go(host.regression),
            )
          : "",
        candidate
          ? step(
              "Inspect test report",
              candidate.passed + " cases passed · v" + flow.version,
              "check",
              () => go("tests/report/" + candidate.report_id),
            )
          : step(
              "Test workflow",
              flow.id
                ? "Check the output of version " + flow.version
                : "Save a version and run test cases",
              "flask",
              host.canOperate() || flow.id ? test : () => go("tests"),
            ),
        deployed
          ? step(
              deployed.name,
              "Endpoint " +
                (deployed.paused ? "paused" : "active") +
                " · v" +
                deployed.workflow_version,
              "signal",
              () => go("deployments/" + deployed.name),
            )
          : step(
              "Deploy workflow",
              candidate ? "Review this tested version" : "See how to publish an endpoint",
              "deploy",
              () =>
                go(
                  candidate && host.canOperate()
                    ? "deployments/promote/" + candidate.report_id
                    : "deployments",
                ),
            ),
        ...(flow.id && flow.version > 1 && host.canOperate()
          ? [
              step("Run an experiment", "Test two versions on identical inputs", "experiment", () =>
                go("experiments/new/" + flow.id),
              ),
            ]
          : []),
        flow.id
          ? step("Review package", "Compare versions and export tests", "package", () =>
              go("packages/" + flow.id),
            )
          : step("Explore starter packages", "Try a workflow with built-in tests", "package", () =>
              go("packages/import"),
            ),
        step(
          "Process a dataset",
          batches?.batches?.length
            ? "View " +
                batches.batches.length +
                " recent " +
                (batches.batches.length === 1 ? "batch" : "batches")
            : "Run a workflow on multiple inputs",
          "combine",
          () => go(!batches?.batches?.length && host.canOperate() ? batchPath() : "batches"),
        ),
      );
    }

    function drawTraffic(jobs) {
      traffic.replaceChildren();
      if (!jobs?.length) return;
      traffic.append(
        el(
          "header",
          "rf-title",
          el("h2", "", "Traffic rehearsals"),
          button("View all rehearsals", () => go("rehearsals"), "rf-link", "arrow"),
        ),
      );
      for (const j of jobs.slice(0, 2)) {
        const label = j.stale
          ? "Outdated"
          : j.verdict === "hold"
            ? "Hold"
            : j.verdict === "pass"
              ? "Passed"
              : "Pending";
        const result = j.stale ? "pending" : j.verdict;
        const row = button(j.name, () => go("rehearsals/" + j.id), "rf-traffic");
        const bar = el("span", "rf-sample");
        const missing = j.total - j.candidate.passed - j.candidate.breached;
        for (const [count, kind] of [
          [j.candidate.passed, "pass"],
          [j.candidate.breached, "breach"],
          [missing, "waiting"],
        ]) {
          for (let i = 0; i < count; i++) bar.append(el("i", kind));
        }
        bar.setAttribute("aria-hidden", "true");
        const changes = j.regressions
          ? j.regressions + " regression" + (j.regressions === 1 ? "" : "s")
          : j.verdict === "pending"
            ? j.finished + " finished"
            : j.changed_outputs + " changed output" + (j.changed_outputs === 1 ? "" : "s");
        row.replaceChildren(
          el(
            "span",
            "rf-trial-title",
            el("strong", "", j.name),
            el("small", "", j.endpoint + " · v" + j.candidate_version),
          ),
          el(
            "span",
            "rf-sample-info",
            bar,
            el("small", "", j.candidate.passed + "/" + j.total + " passed · " + changes),
          ),
          el("span", "rf-result rf-result-" + result, label),
          icon("right"),
        );
        traffic.append(row);
      }
    }

    function drawExperiments(items) {
      trials.replaceChildren();
      if (!items?.length) return;
      const heading = el(
        "header",
        "rf-title",
        el("h2", "", "Latest experiments"),
        button("View all experiments", () => go("experiments"), "rf-link", "arrow"),
      );
      const chart = (version, side, value) => {
        const fill = el("i");
        fill.style.width = (value ?? 0) + "%";
        return el(
          "span",
          "rf-score rf-" + side,
          el("small", "", "v" + version),
          el("span", "rf-track", fill),
          el("strong", "", value == null ? "—" : Number(value.toFixed(1)) + "%"),
        );
      };
      const rows = el("div", "rf-lab-rows");
      for (const job of items.slice(0, 3)) {
        const text =
          job.status === "completed" ? (job.verdict === "pass" ? "Passed" : "Hold") : job.status;
        const row = button(job.name, () => go("experiments/" + job.id), "rf-trial");
        row.replaceChildren(
          el(
            "span",
            "rf-trial-title",
            el("strong", "", job.name),
            el("small", "", job.workflow_name + " · " + job.finished + "/" + job.total + " runs"),
          ),
          el(
            "span",
            "rf-scores",
            chart(job.baseline_version, "baseline", job.baseline.pass_pct),
            chart(job.candidate_version, "candidate", job.candidate.pass_pct),
          ),
          el("span", "rf-result rf-result-" + job.verdict, text),
          icon("right"),
        );
        rows.append(row);
      }
      trials.append(heading, rows);
    }

    function drawStats() {
      const s = insights?.summary;
      const all = deployments?.deployments;
      const metric = (label, value, hint, symbol, destination) => {
        const b = button(label, () => go(destination), "rf-metric");
        b.replaceChildren(
          el("span", "rf-emblem", icon(symbol)),
          el(
            "span",
            "",
            el("small", "", label),
            el("strong", "", value ?? "—"),
            el("small", "", hint),
          ),
        );
        return b;
      };
      stats.replaceChildren(
        metric(
          "Total runs",
          s?.total?.toLocaleString(),
          insights?.partial ? "Partial · 7 days" : "Last 7 days",
          "pulse",
          "insights",
        ),
        metric(
          "Run completion",
          s?.completion_pct == null ? "—" : s.completion_pct + "%",
          s?.failed ? s.failed + " failed" : s?.completed ? "No failed runs" : "No outcomes",
          "check",
          "insights",
        ),
        metric("Median duration", duration(s?.median_s), "Completed runs", "clock", "insights"),
        metric(
          "Live endpoints",
          all?.filter((d) => !d.paused).length,
          all?.length ? all.filter((d) => d.paused).length + " paused" : "Deployments",
          "signal",
          "deployments",
        ),
      );
    }

    function drawOperations(health, calendar) {
      operations.replaceChildren();
      notice.replaceChildren();
      const list = health?.endpoints || [];
      const plans = calendar?.schedules || [];
      if (!list.length && !plans.length) return;
      const incidents = list
        .filter((d) => d.incident)
        .sort((a, b) => b.incident.updated - a.incident.updated);
      const endpoint =
        incidents.find((d) => d.incident.status === "open") ||
        incidents[0] ||
        list.slice().sort((a, b) => (b.last_run?.started || 0) - (a.last_run?.started || 0))[0];
      const blocked = plans.filter((p) => p.status === "blocked");
      const due = plans
        .filter((p) => p.status === "scheduled" && p.next_at != null)
        .sort((a, b) => a.next_at - b.next_at);
      const plan = blocked[0] || due[0];
      if (health?.partial && !incidents.length)
        notice.append(
          button("Partial monitoring coverage", () => go("monitoring"), "rf-incident", "alert"),
        );
      if (incidents.length) {
        const count = incidents.length;
        notice.append(
          button(
            count +
              " unresolved incident" +
              (count === 1 ? "" : "s") +
              (health.partial ? " · partial" : ""),
            () => go(count === 1 ? "monitoring/" + endpoint.name : "monitoring"),
            "rf-incident",
            "alert",
          ),
        );
      }
      const link = (path, symbol, title, desc, extra, caution) => {
        const item = button(title, () => go(path), "rf-operation" + (caution ? " rf-caution" : ""));
        item.replaceChildren(
          el("span", "rf-emblem", icon(symbol)),
          el("span", "rf-op-title", el("strong", "", title), el("small", "", desc)),
          extra || "",
          icon("right"),
        );
        operations.append(item);
      };
      if (endpoint) {
        const bars = el("span", "rf-signals");
        const recent = (endpoint.recent_verdicts || []).slice().reverse();
        for (const verdict of recent) {
          const bar = el("span", "rf-verdict-" + verdict);
          bar.title = verdict;
          bars.append(bar);
        }
        bars.setAttribute("aria-hidden", "true");
        const checked = endpoint.passed + endpoint.breached;
        const summary = checked
          ? endpoint.passed + " of " + checked + " passed checks"
          : "No checks completed";
        link(
          "monitoring/" + endpoint.name,
          "pulse",
          endpoint.name,
          summary + (endpoint.partial ? " · sampled" : "") + (endpoint.paused ? " · paused" : ""),
          recent.length ? bars : null,
          !!endpoint.incident,
        );
      } else
        link(
          "monitoring",
          "pulse",
          "Monitoring",
          health ? "No visible endpoints" : "Unable to load checks",
        );
      let detail = calendar ? "No upcoming runs" : "Unable to load schedules";
      if (blocked.length) detail = blocked.length + " blocked · Review schedule";
      else if (plan)
        detail =
          "Next run · " +
          new Date(plan.next_at * 1000).toLocaleString(undefined, {
            month: "short",
            day: "numeric",
            hour: "numeric",
            minute: "2-digit",
          });
      else if (!calendar?.enabled && calendar) detail = "Unattended runs unavailable";
      link(
        plan ? "schedules/" + plan.id : "schedules",
        "calendar",
        plan?.name || "Schedules",
        detail,
        null,
        blocked.length,
      );
    }

    function drawRecent() {
      const heading = (name, more, route) =>
        el(
          "header",
          "rf-title",
          el("h2", "", name),
          button(more, () => go(route), "rf-link", "arrow"),
        );
      if (!runs?.length) {
        recent.replaceChildren(heading("Starter library", "Builder", "builder"));
        for (const [i, flow] of host.starters.entries()) {
          const b = button(
            flow.name,
            () => {
              choose(flow);
              hero.scrollIntoView({ block: "nearest" });
            },
            "rf-starter",
          );
          b.setAttribute("aria-pressed", current === flow);
          b.replaceChildren(
            el("span", "rf-emblem", icon(["checklist", "keywords", "deploy"][i])),
            el("span", "", el("strong", "", flow.name), el("small", "", flow.description)),
            icon(current === flow ? "check" : "right"),
          );
          recent.append(b);
        }
        return;
      }
      const controls = el("div", "rf-filters");
      const list = el("div", "rf-runs");
      function render() {
        for (const b of controls.children) b.setAttribute("aria-pressed", b.textContent === filter);
        const subset = runs.filter(
          (r) =>
            filter === "All" ||
            (filter === "Active"
              ? ["running", "queued"].includes(r.status)
              : r.status === "failed"),
        );
        list.replaceChildren(
          ...subset.slice(0, 5).map((r) => {
            const row = button(
              r.name,
              async () => {
                try {
                  await host.inspect(r.id);
                } catch (error) {
                  if (error.name !== "AbortError") warning.textContent = error.message;
                }
              },
              "rf-run",
            );
            const version = r.workflow_id.match(/-v(\d+)$/)?.[1];
            row.replaceChildren(
              el(
                "span",
                "",
                r.name,
                version ? " · v" + version : "",
                el("span", "rf-prompt", r.prompt),
              ),
              el("span", "rf-state rf-" + r.status, r.status),
              el("small", "", duration(r.duration)),
              el(
                "small",
                "",
                new Date(r.started).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
              ),
              icon("right"),
            );
            return row;
          }),
        );
        if (!subset.length)
          list.append(
            el(
              "p",
              "rf-empty",
              "No " + filter.toLowerCase() + " runs in the latest " + runs.length + ".",
            ),
          );
      }
      for (const mode of ["All", "Active", "Failed"])
        controls.append(
          button(
            mode,
            () => {
              filter = mode;
              render();
            },
            "",
          ),
        );
      render();
      recent.replaceChildren(heading("Recent runs", "Full history", "history"), controls, list);
    }

    async function load() {
      const id = ++generation;
      clearTimeout(timer);
      const endpoints = [
        "insights?days=7",
        "deployments",
        "runs?limit=10",
        "batches",
        "health",
        "schedules",
        "experiments",
        "rehearsals?limit=2",
      ];
      const data = await Promise.allSettled(endpoints.map((path) => host.api(path)));
      if (id !== generation) return;
      const focus = document.activeElement;
      const label = recent.contains(focus) ? focus.textContent : null;
      [insights, deployments, { runs } = {}, batches] = data.map((d) => d.value);
      const failed = data.find((item) => item.status === "rejected");
      warning.textContent = failed ? "Some data is unavailable. " + failed.reason.message : "";
      drawStats();
      drawOperations(data[4].value, data[5].value);
      drawExperiments(data[6].value?.experiments);
      drawTraffic(data[7].value?.rehearsals);
      drawGuide();
      drawRecent();
      if (label)
        [...recent.querySelectorAll("button")]
          .find((b) => b.textContent === label)
          ?.focus({ preventScroll: true });
      if (failed) return;
      const calendar = data[5].value;
      const next = Math.min(
        ...calendar.schedules
          .filter((p) => p.status === "scheduled" && p.next_at != null)
          .map((p) => p.next_at),
      );
      if (insights?.summary.active || Number.isFinite(next)) {
        const delay = insights?.summary.active
          ? 3000
          : Math.min(300000, Math.max(5000, 1000 * (next - calendar.server_time) + 500));
        const follow = () => {
          if (id !== generation) return;
          if (
            document.hidden ||
            document.querySelector("dialog[open]") ||
            operations.contains(document.activeElement) ||
            trials.contains(document.activeElement) ||
            guide.contains(document.activeElement) ||
            launches.contains(document.activeElement) ||
            notice.contains(document.activeElement)
          )
            timer = setTimeout(follow, 5000);
          else load();
        };
        timer = setTimeout(follow, delay);
      }
    }

    function show() {
      flows = [...saved(), ...host.starters];
      root.replaceChildren(
        el(
          "header",
          "rf-head",
          el("div", "rf-title", el("h1", "", "Command center"), notice),
          el("div", "rf-tools", refresh, batch, host.canOperate() ? add : null),
        ),
        warning,
        hero,
        stats,
        operations,
        el(
          "div",
          "rf-split",
          el("div", "rf-activity-column", traffic, trials, recent),
          el("div", "rf-activity-column", launches, guide),
        ),
      );
      choose(flows.find((f) => (f.blueprint_id || f.name) === selected) || flows[0]);
      load();
    }
    function hide() {
      generation++;
      inspection++;
      deployments = undefined;
      launches.replaceChildren();
      clearTimeout(timer);
    }
    return {
      show,
      hide,
      saved(entry) {
        selected = entry.blueprint_id;
      },
      destroy() {
        hide();
        root.replaceChildren();
      },
    };
  }
  window.FleetOverview = { create };
})();
