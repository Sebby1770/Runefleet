/* Each endpoint keeps its address when the tested workflow revision changes. */
(() => {
  "use strict";
  const { el, button, icon } = window.StudioUI;
  const actions = (...items) => el("div", "rf-tools", ...items);
  const namePattern = "[a-z][a-z0-9]*(-[a-z0-9]+)*";
  const key = () =>
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");
  const label = (d) => d.workflow_name + " · v" + d.workflow_version;
  const score = (d) => d.checks_passed + "/" + d.checks_total + " checks passed";
  const stamp = (seconds) =>
    new Date(seconds * 1000).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    });
  const badge = (d) =>
    d.paused
      ? el("span", "rf-state rf-queued", "Paused")
      : el("span", "rf-state rf-completed", "Live");
  const summary = (title, hint) =>
    el("div", "dp-summary", el("strong", "", title), el("small", "", hint));
  const row = (...items) => el("div", "dp-row", ...items);
  const card = (title, ...items) =>
    el("section", "rf-card dp-card", el("header", "rf-title", el("h2", "", title)), ...items);
  const head = (title, ...items) => el("header", "rf-head", el("h1", "", title), actions(...items));
  const field = (title, input) => el("label", "dp-field", el("span", "", title), input);
  const note = (text) => el("p", "dp-note", text);
  const actionNames = {
    promote: "Promoted",
    pause: "Paused",
    resume: "Resumed",
    rollback: "Rolled back",
  };
  const rootURL = new URL("../", document.baseURI).href.replace(/\/$/, "");
  const endpoint = (name) => rootURL + "/studio/api/deployments/" + name + "/runs";
  function create(host) {
    const root = document.querySelector('[data-panel="deployments"]');
    const modal = el("dialog", "dp-dialog");
    document.body.append(modal);
    const error = el("p", "rf-alert");
    error.setAttribute("role", "alert");
    const write = host.canOperate();
    const go = host.selectView;
    const detail = (name) => go("deployments/" + name);
    const overview = () => go("deployments");
    const back = () => button("All deployments", overview, "rf-link dp-back", "back");
    const report = (d) =>
      d.report_available === false
        ? el("small", "", "Report expired")
        : button("View report", () => go("tests/report/" + d.report_id), "small-button", "flask");
    const promote = (d) => go("deployments/promote/" + d.report_id);
    const test = () => button("Open Test lab", () => go("tests"), "button primary", "flask");
    let epoch = 0,
      timer;

    function index({ deployments, candidates }) {
      const list = card("Endpoints");
      if (!deployments.length) {
        list.append(
          el(
            "div",
            "dp-start",
            el("span", "rf-emblem", icon("signal")),
            el("h3", "", "Publish your first endpoint"),
            note(
              "Choose a passing test report to give a workflow a stable URL. You can switch versions or pause requests without changing the URL.",
            ),
            candidates.length && write
              ? button(
                  "Choose a version",
                  () => ready.scrollIntoView({ block: "start" }),
                  "button primary",
                  "down",
                )
              : test(),
          ),
        );
      }
      for (const d of deployments) {
        const b = button(d.name, () => detail(d.name), "dp-open dp-row");
        b.replaceChildren(
          el("span", "rf-emblem", icon("signal")),
          summary(d.name, label(d)),
          badge(d),
          el("small", "", "Revision " + d.revision),
          icon("right"),
        );
        list.append(b);
      }
      const ready = card("Ready to deploy");
      ready.append(
        note("Only versions with a current, passing report and retained run evidence appear here."),
      );
      if (!candidates.length)
        ready.append(el("p", "rf-empty", "Run a suite in Test lab to qualify a workflow version."));
      for (const c of candidates)
        ready.append(
          row(
            summary(label(c), c.suite_name + " · " + score(c) + " · " + stamp(c.tested_at)),
            actions(
              report(c),
              write ? button("Deploy", () => promote(c), "small-button", "deploy") : null,
            ),
          ),
        );
      root.replaceChildren(
        head(
          "Deployments",
          button("Refresh deployments", () => show(""), "button secondary", "refresh", true),
          deployments.length || candidates.length ? test() : null,
        ),
        error,
        list,
        ready,
      );
    }

    // Keep a request key until a confirmed response or a change to the form.
    function submitter(form, submit, body, onSuccess) {
      const problem = el("p", "rf-alert");
      problem.setAttribute("role", "alert");
      form.append(problem);
      let signature, requestKey;
      const ticket = epoch;
      form.onsubmit = async (event) => {
        event.preventDefault();
        if (submit.disabled) return;
        const { path, payload } = body();
        const value = JSON.stringify([path, payload]);
        if (signature !== value) {
          signature = value;
          requestKey = key();
        }
        submit.disabled = true;
        const editing = [...form.querySelectorAll("input:enabled,select:enabled")];
        for (const control of editing) control.disabled = true;
        problem.textContent = "";
        try {
          const result = await host.api("deployments/" + path, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ...payload, request_key: requestKey }),
          });
          if (ticket === epoch && form.isConnected) onSuccess(result);
        } catch (e) {
          if (ticket === epoch && e.name !== "AbortError")
            problem.textContent =
              e.message || "The request could not be confirmed. Retry with the same values.";
        } finally {
          for (const control of editing) control.disabled = false;
          submit.disabled = false;
        }
      };
    }

    function promotion({ deployments, candidates }, id) {
      const c = candidates.find((item) => item.report_id === id);
      if (!c || !write) {
        root.replaceChildren(
          back(),
          head("Deployment unavailable"),
          card(
            "Check the test report",
            note(
              write
                ? "This report is no longer eligible. Run the current suite again and check that every case passed."
                : "An operator or admin can deploy a tested workflow.",
            ),
            test(),
          ),
        );
        return;
      }
      const matching = deployments.filter((d) => d.suite_id === c.suite_id && d.report_id !== id);
      const target = el("select", "");
      for (const d of matching)
        target.add(
          new Option(d.name + " · v" + d.workflow_version + (d.paused ? " · Paused" : ""), d.name),
        );
      target.add(new Option("Create a new endpoint", ""));
      const name = el("input", "");
      name.type = "text";
      name.autocomplete = "off";
      name.maxLength = 48;
      name.pattern = namePattern;
      name.required = true;
      name.placeholder = "weekly-digest";
      const slug =
        c.workflow_name
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, "-")
          .replace(/^[^a-z]+/, "")
          .slice(0, 42)
          .replace(/-$/, "") || "workflow";
      name.value = slug;
      let suffix = 2;
      while (deployments.some((d) => d.name === name.value)) name.value = slug + "-" + suffix++;
      const nameField = field("Endpoint name", name);
      const hint = note(
        "Start with a lowercase letter. Use lowercase letters, digits and single hyphens.",
      );
      const message = note("");
      const address = el("code", "dp-url");
      const submit = el("button", "button primary");
      submit.type = "submit";
      const selected = () => matching.find((d) => d.name === target.value);
      const rehearse = button(
        "Rehearse first",
        () => go("rehearsals/new/" + selected().name + "/" + c.workflow_id),
        "button secondary",
        "rehearsal",
      );
      const preview = el("div", "dp-rehearsal");
      preview.setAttribute("role", "status");
      let serial = 0,
        launchToken;
      async function review(d) {
        const ticket = ++serial;
        launchToken = undefined;
        submit.disabled = Boolean(d);
        preview.replaceChildren();
        if (!d) return;
        const route = "launches/" + d.name;
        const open = button("Review launch", () => go(route + "/" + id), "rf-link", "launch");
        preview.append(note("Checking launch rules…"));
        try {
          const plan = await host.api(route + "/preflight/" + id);
          if (ticket !== serial) return;
          if (plan.deployment.revision !== d.revision) {
            preview.replaceChildren(note("The endpoint changed. Review its new revision."), open);
            return;
          }
          const ready = plan.verdict === "ready";
          const reasons = plan.checks.filter((check) => ["hold", "pending"].includes(check.status));
          const impact = plan.schedules.length;
          const hint = impact
            ? impact +
              (impact === 1 ? " schedule needs" : " schedules need") +
              " review after promotion."
            : "No schedules are affected.";
          preview.replaceChildren(
            el(
              "div",
              "dp-launch",
              el(
                "strong",
                "",
                ready
                  ? "Ready to promote"
                  : plan.verdict === "review"
                    ? "Approval required"
                    : "Promotion blocked",
              ),
              ...reasons.map((check) => note(check.message)),
              note(hint),
              open,
            ),
          );
          if (plan.can_promote) {
            launchToken = plan.token;
            submit.disabled = false;
          }
          const job = plan.rehearsal;
          if (!job) return;
          const stale = job.stale || job.revision !== d.revision;
          const status = stale
            ? "Outdated rehearsal"
            : job.verdict === "pass"
              ? "Rehearsal passed"
              : job.verdict === "hold"
                ? "Rehearsal on hold"
                : "Rehearsal in progress";
          const warning = stale
            ? "The policy or revision changed. Repeat this comparison."
            : job.verdict === "hold"
              ? "Review failed checks or missing evidence before promoting."
              : job.verdict === "pending"
                ? "Wait for the remaining requests before deciding."
                : "Review changed outputs before promoting.";
          preview.append(
            el(
              "div",
              "dp-evidence",
              el("strong", "rf-result rf-result-" + (stale ? "pending" : job.verdict), status),
              el(
                "span",
                "",
                job.candidate.passed +
                  "/" +
                  job.total +
                  " passed · " +
                  job.regressions +
                  " regression" +
                  (job.regressions === 1 ? "" : "s"),
              ),
              note(warning),
              button("View rehearsal", () => go("rehearsals/" + job.id), "rf-link", "arrow"),
            ),
          );
        } catch {
          if (ticket === serial)
            preview.replaceChildren(
              note("Launch checks unavailable. Refresh to review the latest evidence."),
              button("Retry checks", () => review(d), "small-button", "refresh"),
              open,
            );
        }
      }
      const update = () => {
        const d = selected();
        review(d);
        rehearse.hidden = !d || d.workflow_id === c.workflow_id;
        nameField.hidden = name.disabled = hint.hidden = Boolean(d);
        name.setCustomValidity(
          !d && deployments.some((item) => item.name === name.value)
            ? "This endpoint name is already in use."
            : "",
        );
        message.textContent = d
          ? "Replace v" +
            d.workflow_version +
            " with v" +
            c.workflow_version +
            ". " +
            (d.paused
              ? "This endpoint will stay paused."
              : "New requests will use this version. In-flight requests keep their original version.")
          : "The endpoint will be available to operators in this workspace.";
        address.textContent = endpoint(d?.name || name.value);
        submit.replaceChildren(icon("deploy"), d ? "Promote version" : "Create endpoint");
      };
      target.onchange = name.oninput = update;
      update();
      const form = el(
        "form",
        "rf-card dp-card",
        el("header", "rf-title", el("h2", "", "Configure endpoint")),
        field("Deployment target", target),
        nameField,
        hint,
        address,
        message,
        preview,
        actions(button("Cancel", overview), rehearse, submit),
      );
      submitter(
        form,
        submit,
        () => ({
          path: target.value || name.value,
          payload: {
            action: "promote",
            base_revision: selected()?.revision || 0,
            report_id: id,
            launch_token: launchToken,
          },
        }),
        (d) => detail(d.name),
      );
      const evidence = card(
        "Test evidence",
        summary(label(c), c.suite_name + " · v" + c.suite_version),
        el("div", "dp-pass", icon("check"), score(c)),
        note(c.passed + " cases passed · " + stamp(c.tested_at)),
        report(c),
        note(
          c.requires_agents
            ? "This version uses server agents. Requests may incur provider charges."
            : "This workflow runs offline.",
        ),
      );
      root.replaceChildren(back(), head("Deploy workflow"), el("div", "rf-split", form, evidence));
    }

    function confirm(d, action, prior = null) {
      const send = action === "send";
      const title = send
        ? "Send request"
        : action === "rollback"
          ? "Roll back to v" + prior.workflow_version
          : action === "pause"
            ? "Pause endpoint"
            : "Resume endpoint";
      const info = {
        send:
          label(d) +
          ". This request creates a run visible to the workspace." +
          (d.requires_agents ? " Server agents may incur provider charges." : ""),
        pause: "Reject new requests to " + d.name + ". In-flight runs will continue.",
        resume: "Accept requests on " + d.name + " using " + label(d) + ".",
        rollback:
          "Restore the workflow promoted in revision " +
          prior?.revision +
          ". " +
          (d.paused
            ? "The endpoint will stay paused."
            : "New requests will use the restored workflow."),
      };
      const input = el("textarea", "");
      input.rows = 5;
      input.required = true;
      input.maxLength = 4000;
      input.placeholder = "Enter the input to send to " + d.name;
      input.oninput = () =>
        input.setCustomValidity(input.value.trim() ? "" : "Enter a task prompt.");
      const submit = el("button", "button primary", send ? "Start run" : "Confirm " + action);
      submit.type = "submit";
      const cancel = button("Cancel", () => modal.close());
      const form = el(
        "form",
        "dp-card",
        el("h2", "", title),
        note(info[action]),
        send ? field("Task prompt", input) : null,
        actions(cancel, submit),
      );
      modal.setAttribute("aria-label", title);
      modal.replaceChildren(form);
      submitter(
        form,
        submit,
        () => ({
          path: d.name + (send ? "/runs" : ""),
          payload: send
            ? { prompt: input.value.trim(), expected_revision: d.revision }
            : {
                action,
                base_revision: d.revision,
                ...(prior ? { target_revision: prior.revision } : {}),
              },
        }),
        () => {
          modal.close();
          if (send) host.refreshRuns();
          show(d.name);
        },
      );
      modal.showModal();
      if (send) input.focus();
    }

    function integration(d) {
      const code = el("pre", "dp-sample");
      const controls = el("div", "rf-filters");
      const input = "Review the launch plan.";
      const samples = {
        Python: [
          "from runefleet.client import FleetClient",
          "",
          "fleet = FleetClient(" + JSON.stringify(rootURL) + ")",
          "run = fleet.submit(",
          "    " + JSON.stringify(d.name) + ", " + JSON.stringify(input) + ",",
          '    request_key="launch-001",',
          ")",
          "result = fleet.wait_run(run.id, timeout=60)",
          "print(result.outputs)",
        ].join("\n"),
        cURL:
          "curl --fail-with-body -X POST '" +
          endpoint(d.name).replaceAll("'", "%27") +
          "' \\\n  -H 'Content-Type: application/json' \\\n  -d '" +
          JSON.stringify({ prompt: input, request_key: "launch-001" }) +
          "'",
      };
      function choose(lang) {
        for (const item of controls.children)
          item.setAttribute("aria-pressed", item.textContent === lang);
        code.textContent = samples[lang];
        copy.textContent = "Copy code";
      }
      const copy = button(
        "Copy code",
        async () => {
          try {
            await navigator.clipboard.writeText(code.textContent);
            copy.textContent = "Copied";
          } catch {
            window.getSelection().selectAllChildren(code);
            copy.textContent = "Text selected";
          }
        },
        "small-button",
      );
      for (const lang of Object.keys(samples))
        controls.append(button(lang, () => choose(lang), ""));
      choose("Python");
      return card(
        "Call this endpoint",
        el("div", "rf-title", controls, copy),
        code,
        note(
          "Use a new request key for each input. Reuse it to retry the same request. Protected servers require a bearer token.",
        ),
      );
    }

    function endpointView({ deployment: d, history, runs }) {
      const ticket = epoch;
      const recent = card("Recent requests");
      const place = el("div", "");
      recent.append(place);
      const timeline = card("Revision history");
      for (const entry of history) {
        const revert = write && entry.action === "promote" && d.report_id !== entry.report_id;
        timeline.append(
          row(
            summary(
              "r" +
                entry.revision +
                " · " +
                actionNames[entry.action] +
                " · v" +
                entry.workflow_version,
              entry.author + " · " + stamp(entry.created),
            ),
            actions(
              report(entry),
              revert
                ? button(
                    "Roll back to v" + entry.workflow_version,
                    () => confirm(d, "rollback", entry),
                    "small-button",
                    "undo",
                  )
                : null,
            ),
          ),
        );
      }
      const url = el("code", "dp-url", endpoint(d.name));
      const copy = button(
        "Copy URL",
        async () => {
          try {
            await navigator.clipboard.writeText(url.textContent);
            copy.textContent = "Copied";
          } catch {
            window.getSelection().selectAllChildren(url);
            copy.textContent = "Text selected";
          }
        },
        "small-button",
        "duplicate",
      );
      root.replaceChildren(
        back(),
        head(
          d.name,
          badge(d),
          button("Refresh endpoint", () => show(d.name), "button secondary", "refresh", true),
          write
            ? button(
                d.paused ? "Resume endpoint" : "Pause endpoint",
                () => confirm(d, d.paused ? "resume" : "pause"),
                "button secondary",
                d.paused ? "run" : "pause",
              )
            : null,
          write && !d.paused
            ? button("Send request", () => confirm(d, "send"), "button primary", "run")
            : null,
        ),
        error,
        el(
          "section",
          "rf-card dp-card",
          row(
            summary(label(d), "Revision " + d.revision + " · " + d.suite_name + " · " + score(d)),
            actions(
              report(d),
              write
                ? button(
                    "Rehearse version",
                    () => go("rehearsals/new/" + d.name),
                    "small-button",
                    "rehearsal",
                  )
                : null,
              button("Review candidates", () => go("launches/" + d.name), "small-button", "launch"),
              button(
                "Endpoint activity",
                () => go("activity/endpoint/" + d.name),
                "small-button",
                "activity",
              ),
              button("View health", () => go("monitoring/" + d.name), "small-button", "pulse"),
              write && !d.paused
                ? button(
                    "Schedule run",
                    () => go("schedules/new/" + d.name),
                    "small-button",
                    "calendar",
                  )
                : null,
            ),
          ),
          el("div", "dp-route", el("span", "", "POST"), url, copy),
        ),
        el("div", "dp-columns", el("div", "dp-stack", recent, timeline), integration(d)),
      );

      function render(items) {
        if (!items.length) {
          place.replaceChildren(
            note("Send a request to see its run and the revision that handled it."),
          );
          return;
        }
        place.replaceChildren(
          ...items.map((r) => {
            const b = button(
              "Inspect request",
              async () => {
                try {
                  await host.inspect(r.id);
                } catch (e) {
                  if (ticket === epoch) error.textContent = e.message;
                }
              },
              "dp-open dp-row",
            );
            b.replaceChildren(
              summary(
                r.id.slice(0, 10),
                "Revision " + r.revision + " · " + stamp(r.started / 1000),
              ),
              el("span", "rf-state rf-" + r.status, r.status[0].toUpperCase() + r.status.slice(1)),
              icon("right"),
            );
            return b;
          }),
        );
        if (items.some((r) => ["running", "queued"].includes(r.status)))
          timer = setTimeout(async () => {
            try {
              const update = await host.api("deployments/" + d.name);
              if (ticket !== epoch) return;
              if (update.deployment.revision !== d.revision) {
                error.textContent = "The endpoint changed. Refresh to see the latest revision.";
                return;
              }
              render(update.runs);
            } catch (e) {
              if (ticket === epoch) error.textContent = "Refresh to reconnect. " + e.message;
            }
          }, 1200);
        else if (items.length && runs.some((r) => ["running", "queued"].includes(r.status)))
          host.refreshRuns();
      }
      render(runs);
    }

    function hide() {
      epoch++;
      clearTimeout(timer);
      modal.close();
      modal.replaceChildren();
    }
    async function show(path) {
      hide();
      const ticket = epoch;
      error.textContent = "";
      root.replaceChildren(note("Loading deployments…"));
      try {
        const match = path.match(/^promote\/([0-9a-f]{32})$/);
        if (path && !match && !new RegExp("^" + namePattern + "$").test(path))
          throw Error("Invalid deployment address.");
        const data = await host.api(!path || match ? "deployments" : "deployments/" + path);
        if (ticket !== epoch) return;
        if (match) promotion(data, match[1]);
        else if (path) endpointView(data);
        else index(data);
      } catch (e) {
        if (ticket !== epoch) return;
        error.textContent = e.message || "Deployment unavailable.";
        root.replaceChildren(
          back(),
          head("Deployments"),
          error,
          actions(button("Retry", () => show(path))),
        );
      }
    }
    return {
      show,
      hide,
      destroy() {
        hide();
        modal.remove();
        root.replaceChildren();
      },
    };
  }
  window.StudioDeployments = { create };
})();
