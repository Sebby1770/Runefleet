/* Review a saved definition and its tests together before moving it between workspaces. */
(() => {
  "use strict";
  const { el, button, icon, download, vector } = window.StudioUI;
  const maxBytes = 4 * 1024 * 1024;
  const note = (text) => el("p", "pk-note", text);
  const tools = (...nodes) => el("div", "rf-tools", ...nodes);
  const field = (title, input) => el("label", "dp-field", el("span", "", title), input);
  const card = (...children) => el("section", "rf-card pk-card", ...children);
  const header = (title, ...items) => el("header", "rf-title", el("h2", "", title), ...items);
  const chip = (text, kind = "") => el("span", "pk-chip " + kind, text);
  const names = {
    operation: "Operation",
    name: "Name",
    description: "Description",
    prompt: "Sample input",
    depends_on: "Inputs in order",
    profile_id: "Profile",
    profile_revision: "Profile revision",
    nodes: "Agents",
    checks: "Checks",
    cases: "Test cases",
  };
  const format = (value) =>
    Array.isArray(value) ? value.join(", ") || "None" : String(value ?? "") || "None";
  const count = (n, thing) => n + " " + thing + (n === 1 ? "" : "s");
  const errorBox = () => {
    const box = el("p", "rf-alert");
    box.setAttribute("role", "alert");
    return box;
  };
  function select(options, initial) {
    const box = el("select");
    for (const [id, text] of options) box.add(new Option(text, id, false, id === initial));
    return box;
  }
  // Changed agents may affect downstream outputs even if those definitions are identical.
  function impact(nodes, changes) {
    const direct = new Set(changes.filter((c) => c.area === "agent").map((c) => c.item));
    const downstream = new Set();
    for (let i = 0; i < nodes.length; i++) {
      for (const node of nodes)
        if (
          !direct.has(node.id) &&
          node.depends_on.some((id) => direct.has(id) || downstream.has(id))
        )
          downstream.add(node.id);
    }
    return { direct, downstream };
  }

  function diagram(nodes, marks, onselect) {
    const { points, w, h, width, height } = window.WorkflowCanvas.layout(nodes, false);
    const cols = 1 + Math.round((width - w) / 265),
      rows = 1 + Math.round((height - h) / 133);
    const plane = el("div", "pk-plane");
    plane.style.setProperty("--columns", String(cols));
    plane.style.height = Math.max(175, rows * 83) + "px";
    const point = (id) => {
      const p = points.get(id);
      return { x: ((p.x / 265 + 0.5) * 100) / cols, y: ((p.y / 133 + 0.5) * 100) / rows };
    };
    const links = vector("svg", {
      viewBox: "0 0 100 100",
      preserveAspectRatio: "none",
      "aria-hidden": true,
    });
    plane.append(links);
    for (const n of nodes) {
      const p = point(n.id);
      for (const dep of n.depends_on) {
        const a = point(dep),
          x = (a.x + p.x) / 2;
        links.append(
          vector("path", {
            d:
              "M" +
              a.x +
              " " +
              a.y +
              " C" +
              x +
              " " +
              a.y +
              " " +
              x +
              " " +
              p.y +
              " " +
              p.x +
              " " +
              p.y,
            "vector-effect": "non-scaling-stroke",
            class: marks.direct.has(dep) || marks.downstream.has(dep) ? "pk-affected" : "",
          }),
        );
      }
      const state = marks.direct.has(n.id)
        ? "changed"
        : marks.downstream.has(n.id)
          ? "downstream"
          : "";
      const node = button(n.name, () => onselect(n.id), "pk-node " + state, n.operation);
      node.setAttribute("aria-label", "Inspect " + n.name + (state ? " · " + state : ""));
      node.title = n.name;
      node.style.left = p.x + "%";
      node.style.top = p.y + "%";
      node.replaceChildren(icon(n.operation), el("span", "", n.name));
      plane.append(node);
    }
    return el("div", "pk-scroll", plane);
  }

  function preview(data, comparison = null) {
    const { package: pack, summary: s } = data;
    const { definition: flow, suite } = pack;
    const changes = comparison?.changes || [];
    const marks = impact(flow.nodes, changes);
    const tabs = el("div", "rf-filters pk-tabs");
    const body = el("div", "pk-body");
    const tab = (title, draw) => {
      const control = button(
        title,
        () => {
          for (const item of tabs.children)
            item.setAttribute("aria-pressed", String(item === control));
          body.replaceChildren();
          draw();
        },
        "",
      );
      tabs.append(control);
      return control;
    };
    function drawChanges() {
      if (!changes.length) body.append(note("These workflow definitions are identical."));
      const marked = flow.nodes.filter((n) => marks.downstream.has(n.id));
      if (marked.length)
        body.append(
          note("Downstream of a changed agent · " + marked.map((n) => n.name).join(", ")),
        );
      const previous = comparison.before.definition;
      for (const change of changes) {
        const find = (definition) =>
          change.area === "agent" ? definition.nodes.find((n) => n.id === change.item) : definition;
        const old = find(previous),
          current = find(flow);
        const group = el(
          "section",
          "pk-change",
          header(
            (change.area === "agent" ? (current || old)?.name : flow.name) || change.item,
            chip(change.action, change.action),
          ),
        );
        const fields =
          change.action === "changed"
            ? change.fields
            : ["operation", "description", "depends_on", "profile_id", "profile_revision"];
        for (const key of fields) {
          if (old?.[key] === undefined && current?.[key] === undefined) continue;
          const pair = el("div", "pk-pair");
          for (const [v, record] of [
            [comparison.version, old],
            [comparison.after, current],
          ]) {
            const val = record?.[key];
            const text =
              key === "nodes" && Array.isArray(val) ? val.map((n) => n.id).join(", ") : format(val);
            pair.append(
              el("div", "", el("small", "", "v" + v), el("pre", "", record ? text : "—")),
            );
          }
          group.append(el("strong", "pk-field", names[key] || key), pair);
        }
        body.append(group);
      }
    }
    let initial;
    if (comparison) initial = tab("Changes · " + changes.length, drawChanges);
    const details = new Map();
    const agents = tab("Agents · " + s.nodes, () => {
      for (const n of flow.nodes) {
        const item = el(
          "details",
          "pk-fold",
          el("summary", "", icon(n.operation), el("strong", "", n.name), chip(n.operation)),
          note("ID · " + n.id),
          note("Inputs · " + (n.depends_on.join(" → ") || "Workflow prompt")),
          n.description ? el("pre", "pk-raw", n.description) : null,
          n.profile_id
            ? note("Server profile · " + n.profile_id + " @ " + n.profile_revision)
            : null,
        );
        details.set(n.id, item);
        body.append(item);
      }
      if (flow.prompt)
        body.append(
          el(
            "details",
            "pk-fold",
            el("summary", "", icon("file"), "Sample input"),
            el("pre", "pk-raw", flow.prompt),
          ),
        );
    });
    if (suite)
      tab("Tests · " + s.cases, () => {
        body.append(header(suite.name, chip(count(s.checks, "check"))));
        for (const test of suite.cases) {
          const row = el(
            "details",
            "pk-fold",
            el(
              "summary",
              "",
              icon("flask"),
              el("strong", "", test.name),
              chip(count(test.checks.length, "check")),
            ),
            el("pre", "pk-raw", test.prompt),
          );
          for (const c of test.checks)
            row.append(
              el(
                "div",
                "pk-assert",
                chip(c.node),
                el("strong", "", c.kind),
                el("code", "", c.value),
              ),
            );
          body.append(row);
        }
      });
    tab("JSON", () => body.append(el("pre", "pk-raw pk-json", JSON.stringify(pack, null, 2))));
    (initial || agents).click();
    const inspect = (id) => {
      agents.click();
      const entry = details.get(id);
      entry.open = true;
      entry.querySelector("summary").focus({ preventScroll: true });
      entry.scrollIntoView({ block: "nearest" });
    };
    const head = el(
      "section",
      "pk-hero",
      el(
        "div",
        "pk-hero-title",
        el(
          "div",
          "",
          el(
            "p",
            "rf-eyebrow",
            icon("branch"),
            comparison
              ? "Version impact · v" + comparison.version + " → v" + comparison.after
              : "Package preview",
          ),
          el("h2", "", s.name),
        ),
        el(
          "small",
          "",
          count(s.nodes, "agent") +
            " · " +
            count(s.edges, "connection") +
            " · " +
            count(s.checks, "check"),
        ),
      ),
      diagram(flow.nodes, marks, inspect),
      comparison
        ? el(
            "div",
            "pk-legend",
            el("span", "changed", "Changed or added"),
            el("span", "downstream", "Downstream"),
            el("span", "", "Unchanged"),
          )
        : el("p", "pk-footer", "Final outputs · " + s.outputs.join(", ")),
    );
    return el("div", "pk-stack", head, card(tabs, body));
  }

  function create(host) {
    const root = document.querySelector('[data-panel="packages"]');
    const go = host.selectView;
    const post = (path, payload) =>
      host.api("packages/" + path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    let generation = 0,
      request = 0;
    const heading = (text, ...actions) =>
      el("header", "rf-head", el("h1", "", text), tools(...actions));
    const importLink = () =>
      button("Import package", () => go("packages/import"), "button secondary", "upload");
    const back = () => button("All packages", () => go("packages"), "rf-link dp-back", "back");
    const cli = (pack) => {
      const stem =
        pack.definition.name
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, "-")
          .replace(/^-|-$/g, "") || "workflow";
      const name = stem + ".runefleet.json";
      const command =
        "runefleet package " +
        (pack.suite && !pack.definition.nodes.some((n) => n.operation === "agent")
          ? "test"
          : "validate") +
        " " +
        name;
      const save = button(
        "Download package",
        () => download(JSON.stringify(pack), name, "application/json"),
        "button primary",
        "download",
      );
      const copy = button(
        "Copy command",
        async () => {
          try {
            await navigator.clipboard.writeText(command);
            copy.textContent = "Copied";
          } catch {
            copy.textContent = "Select the command above";
          }
        },
        "small-button",
        "duplicate",
      );
      return card(
        header("Portable file"),
        note(
          "Includes the sample input, output notes and any selected test cases. Check their contents before sharing.",
        ),
        save,
        el("strong", "pk-field", "From the download folder"),
        el("pre", "pk-raw pk-command", command),
        copy,
      );
    };
    function profiles(summary) {
      if (!summary.profiles.length) return note("Uses only built-in operations. Runs offline.");
      return el(
        "div",
        "pk-stack",
        note(
          "Server profiles contain trusted code and can use paid services when run. The file contains references only.",
        ),
        ...summary.profiles.map((p) =>
          chip(
            p.id + " @ " + p.revision + (p.available ? " · Available" : " · Missing"),
            p.available ? "added" : "removed",
          ),
        ),
      );
    }

    async function exportView(path, ticket) {
      const withoutTests = path.endsWith("/only");
      const match =
        /^(bp-([a-f0-9]{32})-v\d+)(?:\/([a-f0-9]{32})\/(\d+)(?:\/(bp-[a-f0-9]{32}-v\d+))?)?$/.exec(
          withoutTests ? path.slice(0, -5) : path,
        );
      if (path && !match) throw Error("Invalid package address.");
      const library = host.library().slice();
      if (!library.length && !path) {
        root.replaceChildren(
          heading("Packages", importLink()),
          card(
            header("Bring a workflow into this workspace"),
            note(
              "Import a Runefleet file or save your first workflow in Builder to export it with test cases.",
            ),
            tools(button("Open builder", () => go("builder"), "button primary", "builder")),
          ),
        );
        return;
      }
      const key = match?.[2] || library[0].blueprint_id;
      const [{ versions }, { suites }] = await Promise.all([
        host.api("blueprints/" + key),
        host.api("test-suites?blueprint_id=" + key),
      ]);
      if (generation !== ticket) return;
      const flow = path ? versions.find((v) => v.id === match[1]) : versions[0];
      if (!flow) throw Error("Workflow version unavailable.");
      if (!library.some((v) => v.blueprint_id === key)) library.unshift(versions[0]);
      if (match?.[3] && !suites.some((s) => s.id === match[3] && s.version === Number(match[4]))) {
        const suite = await host.api("test-suites/" + match[3] + "?version=" + match[4]);
        if (generation !== ticket) return;
        if (suite.blueprint_id !== key)
          throw Error("This test suite belongs to a different workflow.");
        suites.unshift(suite);
      }
      const picker = select(
        library.map((w) => [w.blueprint_id, w.name + " · v" + w.version]),
        key,
      );
      picker.onchange = () =>
        go("packages/" + library.find((w) => w.blueprint_id === picker.value).id);
      const versionName = (v) =>
        "v" + v.version + " · " + new Date(v.created * 1000).toLocaleDateString();
      const version = select(
        versions.map((v) => [v.id, versionName(v)]),
        flow.id,
      );
      const others = versions.filter((v) => v.id !== flow.id);
      const base = select(
        [["", "No comparison"], ...others.map((v) => [v.id, versionName(v)])],
        match?.[5] || others.find((v) => v.version < flow.version)?.id || "",
      );
      const suiteKey = (s) => s.id + "/" + s.version;
      const tests = select(
        [...suites.map((s) => [suiteKey(s), s.name + " · v" + s.version]), ["", "Workflow only"]],
        withoutTests
          ? ""
          : match?.[3]
            ? match[3] + "/" + match[4]
            : suites.length
              ? suiteKey(suites[0])
              : "",
      );
      version.onchange = () => go("packages/" + version.value + "/" + (tests.value || "only"));
      const holder = el("div", "pk-stack"),
        exportPanel = el("div", "pk-stack"),
        error = errorBox();
      const run =
        host.canOperate() && others.length
          ? button(
              "New experiment",
              () =>
                go(
                  "experiments/new/" +
                    flow.id +
                    (tests.value ? "/" + tests.value + (base.value ? "/" + base.value : "") : ""),
                ),
              "button primary",
              "experiment",
            )
          : null;
      root.replaceChildren(
        heading("Packages", importLink(), run),
        el(
          "div",
          "pk-layout",
          el(
            "div",
            "pk-stack",
            card(
              header("Export workflow"),
              field("Workflow", picker),
              field("Version to export", version),
              others.length ? field("Compare with", base) : null,
              field("Include tests", tests),
              note(
                "The map compares workflow definitions. Test selection applies to the download only.",
              ),
            ),
            error,
            exportPanel,
          ),
          holder,
        ),
      );
      const load = async () => {
        const current = ++request;
        error.textContent = "";
        holder.replaceChildren(note("Preparing the workflow preview…"));
        exportPanel.replaceChildren();
        const suite = suites.find((s) => suiteKey(s) === tests.value);
        const before = versions.find((v) => v.id === base.value);
        const url = (id, set) =>
          "packages/export?" +
          new URLSearchParams({
            workflow_id: id,
            ...(set ? { suite_id: set.id, suite_version: set.version } : {}),
          });
        try {
          const [file, previous] = await Promise.all([
            host.api(url(flow.id, suite)),
            before ? host.api(url(before.id)) : null,
          ]);
          if (ticket !== generation || current !== request) return;
          let comparison;
          if (previous) {
            const diff = await post("diff", {
              before: JSON.stringify(previous.package),
              after: JSON.stringify({ ...file.package, suite: null }),
            });
            if (ticket !== generation || current !== request) return;
            comparison = {
              ...diff,
              before: previous.package,
              version: before.version,
              after: flow.version,
            };
          }
          holder.replaceChildren(
            preview(file, comparison),
            card(header("Runtime requirements"), profiles(file.summary)),
          );
          exportPanel.replaceChildren(cli(file.package));
        } catch (e) {
          if (ticket !== generation || current !== request) return;
          holder.replaceChildren();
          error.textContent = e.message + (suite ? " Try selecting Workflow only." : "");
          exportPanel.replaceChildren(tools(button("Retry preview", load)));
        }
      };
      base.onchange = tests.onchange = load;
      await load();
    }

    function importView(ticket) {
      const file = el("input", "pk-file");
      file.type = "file";
      file.accept = ".json,application/json";
      const error = errorBox();
      const stage = el("div", "pk-stack");
      const main = el("div", "pk-stack");
      const name = el("input");
      name.maxLength = 80;
      const review = button(
        "Preview package",
        () => inspect(file.files[0]),
        "button secondary",
        "upload",
      );
      async function inspect(selected) {
        if (!selected || file.disabled) return;
        const active = ++request;
        stage.replaceChildren();
        main.replaceChildren();
        error.textContent = "";
        review.disabled = true;
        try {
          if (selected.size > maxBytes) throw Error("Choose a file up to 4 MiB.");
          const content = new TextDecoder("utf-8", { fatal: true }).decode(
            await selected.arrayBuffer(),
          );
          if (active !== request || ticket !== generation) return;
          const data = await post("preview", { content });
          if (active !== request || ticket !== generation) return;
          name.value = data.summary.name;
          main.replaceChildren(preview(data));
          let pending;
          const save = button(
            "Import as new workflow",
            async () => {
              if (!name.value.trim()) {
                error.textContent = "Enter a workflow name.";
                name.focus();
                return;
              }
              if (save.disabled) return;
              error.textContent = "";
              file.disabled = review.disabled = save.disabled = name.disabled = true;
              if (pending?.name !== name.value.trim())
                pending = {
                  name: name.value.trim(),
                  content,
                  request_key: Array.from(crypto.getRandomValues(new Uint8Array(16)), (v) =>
                    v.toString(16).padStart(2, "0"),
                  ).join(""),
                };
              try {
                const result = await post("import", pending);
                if (ticket !== generation) return;
                host.published(result.workflow);
                const w = result.workflow;
                root.replaceChildren(
                  back(),
                  heading("Package imported"),
                  card(
                    header(w.name, chip("Version " + w.version, "added")),
                    note(
                      result.suite
                        ? "Imported " +
                            result.suite.name +
                            " with " +
                            count(result.suite.cases.length, "case") +
                            "."
                        : "Imported the workflow without a test suite.",
                    ),
                    note("The new workflow is ready to review. No agents have run."),
                    tools(
                      button("Open builder", () => host.edit(w), "button primary", "builder"),
                      button(
                        "Open Test lab",
                        () => go("tests/" + w.id),
                        "button secondary",
                        "flask",
                      ),
                      button(
                        "View package",
                        () => go("packages/" + w.id),
                        "button secondary",
                        "package",
                      ),
                    ),
                  ),
                );
              } catch (e) {
                if (ticket === generation) error.textContent = e.message;
              } finally {
                file.disabled = review.disabled = save.disabled = name.disabled = false;
              }
            },
            "button primary",
            "package",
          );
          const ready = host.canOperate() && data.summary.can_import;
          stage.replaceChildren(
            card(
              header("Review import"),
              profiles(data.summary),
              ready ? field("New workflow name", name) : null,
              note(
                !host.canOperate()
                  ? "Only operators can save a workflow."
                  : ready
                    ? "This saves a separate copy for your workspace. Your other versions and deployments stay unchanged."
                    : "Register the missing profile versions before importing.",
              ),
              ready ? save : null,
            ),
          );
        } catch (e) {
          if (active === request && ticket === generation) error.textContent = e.message;
        } finally {
          if (active === request && ticket === generation) review.disabled = !file.files.length;
        }
      }
      review.disabled = true;
      const intro = () =>
        card(
          header("What travels with a package?"),
          note(
            "A workflow definition includes its agents, connections and sample input. A test suite can include prompts and expected outputs.",
          ),
          note("Credentials, run history, deployments and schedules stay in the source workspace."),
          note(
            "Preview validates the file on your Studio server. It does not publish the workflow or execute agents.",
          ),
        );
      file.onchange = () => {
        request++;
        review.disabled = !file.files.length;
        error.textContent = "";
        main.replaceChildren(intro());
        stage.replaceChildren();
      };
      const starters = el("div", "pk-starters");
      host
        .api("packages/starters")
        .then(({ starters: examples }) => {
          if (ticket !== generation || !examples.length) return;
          starters.append(
            header("Starter packages"),
            note("Each includes three test cases that run offline."),
          );
          for (const item of examples) {
            const example = button(
              item.summary.name,
              () => {
                if (file.disabled) return;
                file.value = "";
                inspect(new Blob([JSON.stringify(item.package)], { type: "application/json" }));
              },
              "pk-example",
            );
            const symbol =
              { "support-handoff": "agent", "launch-review": "deploy", "editorial-brief": "brief" }[
                item.slug
              ] || "package";
            example.replaceChildren(
              el("span", "rf-emblem", icon(symbol)),
              el(
                "span",
                "",
                el("strong", "", item.summary.name),
                el(
                  "small",
                  "",
                  count(item.summary.nodes, "agent") + " · " + count(item.summary.checks, "check"),
                ),
              ),
              icon("right"),
            );
            starters.append(example);
          }
        })
        .catch(() => {
          if (ticket === generation)
            starters.append(
              note("Starter packages are unavailable. You can still preview a local file."),
            );
        });
      main.replaceChildren(intro());
      root.replaceChildren(
        back(),
        heading("Import package"),
        el(
          "div",
          "pk-layout",
          el(
            "div",
            "pk-stack",
            card(
              header("Choose a file"),
              field("Runefleet JSON file", file),
              note("Up to 4 MiB. Preview sends the file to this Studio server for validation."),
              review,
            ),
            error,
            stage,
            starters,
          ),
          main,
        ),
      );
    }
    const hide = () => {
      generation++;
      request++;
      root.replaceChildren();
    };
    async function show(path = "") {
      hide();
      const ticket = generation;
      root.replaceChildren(note("Loading packages…"));
      try {
        if (path === "import") importView(ticket);
        else await exportView(path, ticket);
      } catch (e) {
        if (ticket === generation)
          root.replaceChildren(
            heading("Packages", importLink()),
            el("p", "rf-alert", e.message),
            tools(
              button("Retry", () => show(path)),
              button("View library", () => go("packages")),
            ),
          );
      }
    }
    return { show, hide, destroy: hide };
  }
  window.StudioPackages = { create };
})();
