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
    const recent = el("section", "rf-card rf-activity");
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

    function drawGuide() {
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
          : null,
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
      const endpoints = ["insights?days=7", "deployments", "runs?limit=10", "batches"];
      const data = await Promise.allSettled(endpoints.map((path) => host.api(path)));
      if (id !== generation) return;
      const focus = document.activeElement;
      const label = recent.contains(focus) ? focus.textContent : null;
      [insights, deployments, { runs } = {}, batches] = data.map((d) => d.value);
      const failed = data.find((item) => item.status === "rejected");
      warning.textContent = failed ? "Some data is unavailable. " + failed.reason.message : "";
      drawStats();
      drawGuide();
      drawRecent();
      if (label)
        [...recent.querySelectorAll("button")]
          .find((b) => b.textContent === label)
          ?.focus({ preventScroll: true });
      if (insights?.summary.active && !failed) timer = setTimeout(load, 3000);
    }

    function show() {
      flows = [...saved(), ...host.starters];
      root.replaceChildren(
        el(
          "header",
          "rf-head",
          el("h1", "", "Command center"),
          el("div", "rf-tools", refresh, batch, host.canOperate() ? add : null),
        ),
        warning,
        hero,
        stats,
        el("div", "rf-split", recent, guide),
      );
      choose(flows.find((f) => (f.blueprint_id || f.name) === selected) || flows[0]);
      load();
    }
    function hide() {
      generation++;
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
