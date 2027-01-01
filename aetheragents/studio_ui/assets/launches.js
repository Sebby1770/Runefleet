/* A preflight is a read-only snapshot. All changes require an explicit confirmation. */
(() => {
  "use strict";
  const { el, button, icon, vector, download } = window.StudioUI;
  const tools = (...items) => el("div", "rf-tools", ...items);
  const title = (label, ...items) => el("div", "rf-title", el("h2", "", label), ...items);
  const card = (...items) => el("section", "rf-card lc-card", ...items);
  const note = (...text) => el("p", "lc-note", ...text);
  const field = (label, input) => el("label", "dp-field", el("span", "", label), input);
  const count = (n, label) => n + " " + label + (n === 1 ? "" : "s");
  const time = (seconds) =>
    new Date(seconds * 1000).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    });
  const version = (item) => "v" + item.workflow_version;
  const badge = (status, label) => el("span", "lc-badge lc-" + status, label || status);
  const ruleAge = (r) => (r.max_age_hours ? count(r.max_age_hours, "hour") : "No limit");
  const ruleSamples = (r) =>
    r.require_rehearsal ? count(r.min_samples, "sample") + " minimum" : "Optional";
  const checkIcons = {
    tests: "flask",
    rehearsal: "rehearsal",
    freshness: "clock",
    approval: "launch",
  };
  const checkTitles = {
    tests: "Tests",
    rehearsal: "Rehearsal",
    freshness: "Freshness",
    approval: "Approval",
  };
  const statuses = { pass: "Passed", hold: "On hold", optional: "Optional", pending: "Pending" };
  function alert() {
    const error = el("p", "rf-alert");
    error.setAttribute("role", "alert");
    return error;
  }
  function select(label, options, selected, onChange) {
    const picker = el("select");
    picker.setAttribute("aria-label", label);
    for (const [id, text] of options) {
      const opt = el("option", "", text);
      opt.value = id;
      opt.selected = selected === id;
      picker.append(opt);
    }
    picker.onchange = () => onChange(picker.value);
    return el("label", "lc-picker", el("span", "", label), picker, icon("down"));
  }
  function ledgers(rows) {
    return el(
      "dl",
      "lc-ledger",
      ...rows.map(([key, value]) => el("div", "", el("dt", "", key), el("dd", "", value))),
    );
  }
  function reviewNotes(review) {
    const entry = (label, actor, at, text) =>
      el(
        "div",
        "lc-comment",
        el("small", "", label + " by ", el("b", "", actor), " · ", time(at)),
        el("p", "", text),
      );
    return el(
      "div",
      "lc-discussion",
      entry("Requested", review.requested_by, review.requested_at, review.request_note),
      review.decision
        ? entry(
            { approve: "Approved", reject: "Rejected", withdraw: "Withdrawn" }[review.decision],
            review.decided_by,
            review.decided_at,
            review.decision_note,
          )
        : null,
    );
  }

  function focusCheck(target) {
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: "center" });
  }

  // Two version markers and four interactive checks sit on one shared baseline.
  function checkPath(data, targets) {
    const { deployment, candidate, checks, rehearsal, verdict } = data;
    function description({ key, status }) {
      if (status !== "pass") return statuses[status];
      if (key === "tests") return candidate.passed + "/" + candidate.total + " passed";
      if (key === "rehearsal" && rehearsal) return count(rehearsal.total, "sample");
      return key === "approval" ? "Approved" : "Current";
    }
    function marker(item, kind, label) {
      const orbit = vector(
        "svg",
        { viewBox: "0 0 90 90", "aria-hidden": true },
        vector("circle", { cx: 45, cy: 45, r: 42, opacity: 0.38, "stroke-dasharray": "1 4" }),
        vector("circle", { cx: 45, cy: 45, r: 37, opacity: 0.5 }),
        vector("circle", {
          cx: 45,
          cy: 45,
          r: 37,
          "stroke-width": 2,
          "stroke-dasharray": "64 13 15 140",
          "stroke-linecap": "round",
        }),
        vector("circle", { cx: 82, cy: 45, r: 2, fill: "currentColor" }),
      );
      return el(
        "div",
        "lc-marker lc-" + kind,
        el("span", "lc-orbit", orbit, el("b", "", version(item))),
        el("strong", "", label),
        el(
          "small",
          "",
          kind === "current" ? "Revision " + item.revision : "Report " + item.report_id.slice(0, 7),
        ),
      );
    }
    const nodes = checks.map((check) => {
      const { key, status } = check;
      const target = targets[key];
      const step = button("", () => focusCheck(target), "lc-step lc-" + status);
      step.append(
        el(
          "span",
          "lc-hub",
          icon(checkIcons[key]),
          el(
            "span",
            "",
            icon({ pass: "check", hold: "alert", pending: "clock", optional: "minus" }[status]),
          ),
        ),
        el("strong", "", checkTitles[key]),
        el("small", "", description(check)),
      );
      step.title = check.message;
      return step;
    });
    return el(
      "div",
      "lc-path",
      marker(deployment, "current", deployment.paused ? "Paused" : "Current"),
      el("div", "lc-steps", ...nodes),
      marker(candidate, verdict, "Candidate"),
    );
  }

  function create(host) {
    const root = document.querySelector('[data-panel="launches"]');
    const modal = el("dialog", "dp-dialog lc-dialog");
    document.body.append(modal);
    const go = host.selectView,
      operate = host.canOperate(),
      admin = host.identity.role === "admin";
    const link = (label, path, glyph) => button(label, () => go(path), "rf-link", glyph);
    const report = (id) => link("Test report", "tests/report/" + id, "flask");
    const choose = (endpoint, id) => go("launches/" + endpoint + (id ? "/" + id : ""));
    const error = alert();
    let epoch = 0,
      active = "",
      tab = "preflight",
      pending;
    const refresh = () => show(active, tab);
    const reload = () =>
      button("Refresh launch control", refresh, "button secondary", "refresh", true);
    const reviewPath = (r) => "launches/" + r.endpoint + "/" + r.report_id;

    // Preserve the key across retries, including a lost response followed by closing
    // and reopening the dialog. A changed note or snapshot starts a new request.
    function confirm({ heading, action, items, path, payload, success }) {
      const ticket = epoch,
        failure = alert();
      const cancel = button("Cancel", () => modal.close());
      const retry = button("Refresh preflight", refresh, "rf-link", "refresh");
      retry.hidden = true;
      const submit = button(action, () => form.requestSubmit(), "button primary");
      const controls = el("fieldset", "", ...items);
      const form = el(
        "form",
        "",
        el("h2", "", heading),
        controls,
        failure,
        tools(retry, cancel, submit),
      );
      form.onsubmit = async (e) => {
        e.preventDefault();
        if (submit.disabled) return;
        try {
          const data = payload();
          const signature = path + JSON.stringify(data);
          if (pending?.signature !== signature)
            pending = {
              signature,
              key: Array.from(crypto.getRandomValues(new Uint32Array(4)), (n) =>
                n.toString(16).padStart(8, "0"),
              ).join(""),
            };
          controls.disabled = cancel.disabled = submit.disabled = true;
          retry.hidden = true;
          failure.textContent = "";
          const result = await host.api(path, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ...data, request_key: pending.key }),
          });
          if (ticket !== epoch) return;
          pending = null;
          modal.close();
          success(result);
        } catch (err) {
          if (ticket !== epoch || err.name === "AbortError") return;
          failure.textContent = err.message;
          retry.hidden = false;
        } finally {
          controls.disabled = cancel.disabled = submit.disabled = false;
        }
      };
      modal.oncancel = (e) => {
        if (submit.disabled) e.preventDefault();
      };
      modal.setAttribute("aria-label", heading);
      modal.replaceChildren(form);
      modal.showModal();
      cancel.focus();
    }

    function editRules(name, r) {
      const toggle = (label, value) => {
        const input = el("input");
        input.type = "checkbox";
        input.checked = value;
        return { input, label: el("label", "lc-toggle", input, label) };
      };
      const number = (value, max) => {
        const input = el("input");
        input.type = "number";
        input.min = "1";
        input.max = String(max);
        input.value = value ?? "";
        return input;
      };
      const rehearsal = toggle("Require a passing traffic rehearsal", r.require_rehearsal);
      const approval = toggle("Require independent approval", r.require_approval);
      const samples = number(r.min_samples, 10);
      samples.required = true;
      samples.disabled = !rehearsal.input.checked;
      rehearsal.input.onchange = () => {
        samples.disabled = !rehearsal.input.checked;
      };
      const age = number(r.max_age_hours, 8760);
      age.placeholder = "No limit";
      confirm({
        heading: "Edit launch rules",
        action: "Save rules",
        items: [
          note(
            "Changes apply to future promotions of ",
            el("b", "", name),
            ". Saving new rules invalidates existing reviews.",
          ),
          rehearsal.label,
          field("Minimum samples (1–10)", samples),
          field("Maximum evidence age in hours (1–8760)", age),
          note("Applies to test runs and any required rehearsal. Leave blank for no time limit."),
          approval.label,
          note(
            "A different approver or admin must sign off. A workspace with only one user cannot approve its own requests.",
          ),
        ],
        path: "launches/" + name + "/rules",
        payload: () => ({
          base_version: r.version,
          require_rehearsal: rehearsal.input.checked,
          min_samples: rehearsal.input.checked ? samples.valueAsNumber : r.min_samples,
          max_age_hours: age.value ? age.valueAsNumber : null,
          require_approval: approval.input.checked,
        }),
        success: refresh,
      });
    }

    function decide(d, action, label) {
      const request = action === "request",
        text = el("textarea");
      text.required = true;
      text.maxLength = 500;
      text.rows = 3;
      confirm({
        heading: label,
        action: {
          request: "Submit request",
          approve: "Confirm approval",
          reject: "Confirm rejection",
          withdraw: "Confirm withdrawal",
        }[action],
        items: [
          note(
            el("b", "", d.endpoint),
            " · ",
            version(d.deployment),
            " → ",
            version(d.candidate),
            " · Revision ",
            d.deployment.revision,
            " · Rules v",
            d.rules.version,
          ),
          request
            ? note(
                "A different approver or admin must review this evidence. After approval, an operator must promote the candidate separately.",
              )
            : reviewNotes(d.review),
          action === "approve"
            ? note(
                "Approving signs off on this evidence. An operator must still promote the candidate.",
              )
            : null,
          field(request ? "Request note" : "Decision note", text),
          note("Up to 500 characters. Visible to everyone in this workspace."),
        ],
        path: "launches/" + d.endpoint + "/reviews" + (request ? "" : "/" + d.review.id),
        payload: () => {
          const message = text.value.trim();
          if (!message) throw Error("Add a note to explain your decision.");
          return request
            ? { token: d.token, report_id: d.candidate.report_id, note: message }
            : { action, note: message };
        },
        success: refresh,
      });
    }
    function promote(d) {
      const { candidate: c, deployment: current, endpoint } = d;
      confirm({
        heading: "Promote " + version(c) + " to " + endpoint + "?",
        action: "Confirm promotion",
        items: [
          note(
            current.paused
              ? "The endpoint will stay paused. After resuming, requests will use "
              : "New requests to this endpoint will use ",
            el("b", "", c.workflow_name + " " + version(c)),
            " instead of ",
            version(current),
            ".",
          ),
          ledgers([
            ["Current revision", current.revision],
            ["Test suite", c.suite_name + " v" + c.suite_version],
            ["Launch rules", "v" + d.rules.version],
            ["Linked schedules", d.schedules.length],
          ]),
          d.schedules.length
            ? note("Linked schedules will stop running until you rebind them to the new revision.")
            : null,
          note("The server checks this evidence again before changing the endpoint."),
        ],
        path: "deployments/" + endpoint,
        payload: () => ({
          action: "promote",
          base_revision: current.revision,
          report_id: c.report_id,
          launch_token: d.token,
        }),
        success: () => go("deployments/" + endpoint),
      });
    }
    function actions(d) {
      const result = tools();
      const add = (action, label, primary = false) => {
        result.append(
          button(
            label,
            () => decide(d, action, label),
            primary ? "button primary" : "button secondary",
          ),
        );
      };
      const r = d.review;
      if (r?.status === "pending") {
        if (r.can_withdraw && operate) add("withdraw", "Withdraw request");
        if (
          r.can_decide &&
          (admin || host.identity.role === "approver") &&
          r.requested_by !== host.identity.user
        ) {
          add("reject", "Reject");
          add("approve", "Approve", true);
        }
      }
      if (d.can_request && operate) add("request", "Request review", true);
      if (d.can_promote && operate && d.verdict === "ready") {
        result.append(
          button("Promote " + version(d.candidate), () => promote(d), "button primary", "deploy"),
        );
      }
      return result;
    }

    function verdict(d, targets) {
      const ready = d.verdict === "ready",
        blocked = d.verdict === "blocked";
      const holds = d.checks.filter((c) => c.status === "hold");
      let reason;
      if (ready) {
        reason =
          d.can_promote && operate
            ? "All required checks passed. Confirm to change this endpoint."
            : "All required checks passed. An operator or admin can promote this version.";
      } else if (blocked) {
        reason =
          holds.find((c) => c.key !== "approval")?.message ||
          "Check the evidence below before promoting.";
      } else if (d.review?.status === "pending") {
        reason =
          d.review.requested_by === host.identity.user
            ? "You requested this review. Another approver or admin must decide."
            : "Requested by " + d.review.requested_by + " · " + time(d.review.requested_at);
      } else {
        reason =
          d.can_request && operate
            ? "Send the evidence to an independent reviewer."
            : "An operator or admin must request an independent review.";
      }
      const controls = actions(d);
      if (blocked && holds.length) {
        controls.append(
          button(
            "Inspect check",
            () => focusCheck(targets[holds[0].key]),
            "button secondary",
            "checklist",
          ),
        );
      }
      const status = el(
        "div",
        "lc-verdict lc-" + d.verdict,
        el("span", "lc-seal", icon(ready ? "check" : blocked ? "alert" : "clock")),
        el(
          "div",
          "",
          el(
            "h2",
            "",
            ready ? "Ready to promote" : blocked ? "Promotion blocked" : "Approval required",
          ),
          note(reason),
        ),
        controls,
      );
      status.setAttribute("aria-live", "polite");
      return status;
    }

    function evidence(d) {
      const targets = {};
      const detail = card(title("Launch checks", el("small", "", "Checked " + time(d.as_of))));
      for (const c of d.checks) {
        const actions = tools(),
          item = el("div", "lc-proof");
        const row = el(
          "section",
          "lc-check lc-" + c.status,
          el("span", "lc-check-icon", icon(checkIcons[c.key])),
          item,
        );
        row.tabIndex = -1;
        targets[c.key] = row;
        item.append(
          el("div", "lc-check-title", el("h3", "", c.label), badge(c.status, statuses[c.status])),
          note(c.message),
        );
        if (c.key === "tests") {
          const v = d.candidate;
          item.append(
            el(
              "small",
              "",
              v.suite_name +
                " v" +
                v.suite_version +
                " · " +
                v.checks_passed +
                "/" +
                v.checks_total +
                " assertions",
            ),
          );
          actions.append(report(v.report_id));
        } else if (c.key === "rehearsal") {
          if (d.rehearsal) {
            const r = d.rehearsal;
            item.append(
              el(
                "small",
                "",
                r.name +
                  " · " +
                  count(r.total, "sample") +
                  " · " +
                  count(r.regressions, "regression"),
              ),
            );
            actions.append(link("View rehearsal", "rehearsals/" + r.id, "rehearsal"));
          }
          if (operate && d.candidate.workflow_id !== d.deployment.workflow_id)
            actions.append(
              link(
                "New rehearsal",
                "rehearsals/new/" + d.endpoint + "/" + d.candidate.workflow_id,
                "plus",
              ),
            );
        } else if (c.key === "freshness" && d.expires_at) {
          item.append(
            el(
              "small",
              "",
              (d.expires_at > d.as_of ? "Expires " : "Expired ") + time(d.expires_at),
            ),
          );
        } else if (c.key === "approval" && d.review) {
          if (d.review.status === "stale")
            item.append(el("small", "", "Previous review · Evidence or rules have changed"));
          item.append(reviewNotes(d.review));
        }
        if (actions.childElementCount) item.append(actions);
        detail.append(row);
      }
      return { detail, targets };
    }

    function impact(d) {
      const c = d.candidate;
      const after = card(
        title("Deployment impact"),
        ledgers([
          ["Endpoint", link(d.endpoint, "deployments/" + d.endpoint, "deploy")],
          ["Workflow", c.workflow_name],
          ["Revision", d.deployment.revision + " → " + (d.deployment.revision + 1)],
          ["Health policy", link("v" + d.policy_version, "monitoring/" + d.endpoint, "pulse")],
        ]),
      );
      const schedules = el(
        "div",
        "lc-schedules",
        el("b", "", "Linked schedules · " + d.schedules.length),
        note("Rebind these schedules after promotion to keep them running."),
      );
      for (const s of d.schedules)
        schedules.append(
          el("div", "", link(s.name, "schedules/" + s.id, "calendar"), el("small", "", s.state)),
        );
      if (d.schedules.length) after.append(schedules);
      else after.append(note("No linked schedules."));
      if (c.workflow_id !== d.deployment.workflow_id)
        after.append(
          tools(
            link(
              "Compare workflows",
              [
                "packages",
                c.workflow_id,
                c.suite_id,
                c.suite_version,
                d.deployment.workflow_id,
              ].join("/"),
              "compare",
            ),
          ),
        );
      return after;
    }
    function rulesCard(name, r) {
      return card(
        title(
          "Launch rules",
          admin ? button("Edit rules", () => editRules(name, r), "small-button", "settings") : null,
        ),
        ledgers([
          ["Rehearsal", ruleSamples(r)],
          ["Evidence age", ruleAge(r)],
          ["Approval", r.require_approval ? "Independent" : "Optional"],
        ]),
        el(
          "small",
          "",
          r.version
            ? "v" + r.version + " · " + r.author + " · " + time(r.created)
            : "Default rules",
        ),
      );
    }
    function brief(d) {
      const ticket = epoch;
      const save = button(
        "Download brief",
        async () => {
          save.disabled = true;
          error.textContent = "";
          try {
            const file = await host.api(
              "launches/" + d.endpoint + "/preflight/" + d.candidate.report_id + "/brief",
            );
            if (ticket === epoch)
              download(
                file.html,
                "runefleet-" + d.endpoint + "-" + version(d.candidate) + "-launch.html",
                "text/html",
              );
          } catch (err) {
            if (ticket === epoch && err.name !== "AbortError") error.textContent = err.message;
          } finally {
            save.disabled = false;
          }
        },
        "button secondary",
        "download",
      );
      save.title = "Download brief";
      save.setAttribute("aria-label", save.title);
      return save;
    }

    function queue(index) {
      const filters = el("select", "lc-filter");
      filters.setAttribute("aria-label", "Filter reviews");
      const statuses = ["pending", "approved", "rejected", "withdrawn", "applied", "stale"];
      for (const value of ["", ...statuses]) {
        const option = el(
          "option",
          "",
          value ? value[0].toUpperCase() + value.slice(1) : "All reviews",
        );
        option.value = value;
        filters.append(option);
      }
      const list = el("div", "lc-events");
      const search = el("input", "lc-filter");
      search.type = "search";
      search.placeholder = "Endpoint or requester";
      search.setAttribute("aria-label", search.placeholder);
      const rerender = () => {
        const term = search.value.trim().toLowerCase();
        const rows = index.reviews.filter(
          (r) =>
            (!filters.value || filters.value === r.status) &&
            [r.endpoint, r.requested_by].some((v) => v.toLowerCase().includes(term)),
        );
        list.replaceChildren(
          ...rows.map((r) => {
            const current = ["approved", "pending"].includes(r.status);
            return el(
              "article",
              "lc-event",
              el("span", "lc-check-icon", icon("launch")),
              el(
                "div",
                "",
                el(
                  "div",
                  "lc-check-title",
                  el("h3", "", r.endpoint + " · " + version(r)),
                  badge(r.status),
                ),
                el(
                  "small",
                  "",
                  "Revision " +
                    r.revision +
                    " · Rules v" +
                    r.rules_version +
                    " · Policy v" +
                    r.policy_version,
                ),
                reviewNotes(r),
              ),
              tools(
                current
                  ? button("Open preflight", () => go(reviewPath(r)), "small-button", "arrow")
                  : report(r.report_id),
              ),
            );
          }),
        );
        if (!rows.length)
          list.append(
            note(
              index.reviews.length
                ? "No reviews match these filters."
                : "No review requests yet. When independent approval is required, operators can send passing candidates here for review.",
            ),
          );
      };
      filters.onchange = search.oninput = rerender;
      rerender();
      return card(title("Workspace reviews", tools(search, filters)), list);
    }

    function history(d) {
      const events = [];
      function event(at, glyph, label, detail, action) {
        events.push({
          at,
          node: el(
            "article",
            "lc-event",
            el("span", "lc-check-icon", icon(glyph)),
            el("div", "", el("h3", "", label), el("small", "", time(at)), detail),
            action,
          ),
        });
      }
      for (const h of d.history) {
        const action = {
          promote: "Promoted",
          pause: "Paused",
          resume: "Resumed",
          rollback: "Rolled back to",
        }[h.action];
        event(
          h.created,
          "deploy",
          action + " " + version(h) + " · Revision " + h.revision,
          note(h.author + " · " + h.workflow_name),
          h.report_available ? report(h.report_id) : null,
        );
      }
      for (const r of d.rules_history) {
        if (!r.version) continue;
        event(
          r.created,
          "settings",
          "Updated launch rules · v" + r.version,
          note(
            r.author +
              " · Rehearsal → " +
              ruleSamples(r) +
              " · Age → " +
              ruleAge(r) +
              " · Approval → " +
              (r.require_approval ? "Required" : "Optional"),
          ),
        );
      }
      for (const r of d.reviews) {
        event(
          r.decided_at || r.requested_at,
          "launch",
          "Review for " + version(r) + " · Revision " + r.revision,
          reviewNotes(r),
          badge(r.status),
        );
      }
      events.sort((a, b) => b.at - a.at);
      return card(
        title(
          "History · " + d.deployment.name,
          link("Deployment", "deployments/" + d.deployment.name, "deploy"),
        ),
        el("div", "lc-events", ...events.map((e) => e.node)),
      );
    }
    function frame(index, detail) {
      const reviews = index.reviews.filter((r) => r.status === "pending").length;
      const views = el("div", "lc-tabs");
      views.setAttribute("role", "group");
      views.setAttribute("aria-label", "Launch views");
      for (const [key, label] of [
        ["preflight", "Preflight"],
        ["queue", "Review queue"],
        ["history", "History"],
      ]) {
        const b = button(
          label,
          async () => {
            await show(active, key);
            if (!root.hidden && tab === key)
              root.querySelector('.lc-tab[aria-pressed="true"]')?.focus({ preventScroll: true });
          },
          "lc-tab",
        );
        b.setAttribute("aria-pressed", String(key === tab));
        if (key === "queue" && reviews) b.append(el("span", "", reviews));
        views.append(b);
      }
      root.replaceChildren(
        el(
          "div",
          "rf-head lc-head",
          el("h1", "", "Launch control"),
          tools(reload(), detail ? brief(detail) : null),
        ),
        views,
        error,
      );
    }

    const endpointSelector = (index, name) =>
      select(
        "Endpoint",
        index.endpoints.map((t) => [t.deployment.name, t.deployment.name]),
        name,
        (n) => choose(n),
      );
    function preflight(index, target, d, issue) {
      const { candidates, deployment } = target,
        name = deployment.name;
      const versions = candidates.map((c) => [
        c.report_id,
        version(c) + " · " + c.workflow_name + " · " + time(c.tested_at),
      ]);
      if (!d) versions.unshift(["", candidates.length ? "Select a report" : "No eligible reports"]);
      if (d && !versions.some(([id]) => id === d.candidate.report_id)) {
        versions.unshift([
          d.candidate.report_id,
          version(d.candidate) + " · " + d.candidate.workflow_name,
        ]);
      }
      const candidate = select("Candidate report", versions, d?.candidate.report_id || "", (id) =>
        choose(name, id),
      );
      candidate.querySelector("select").disabled = !versions[0][0] && !candidates.length;
      const pickers = el("div", "lc-pickers", endpointSelector(index, name), candidate);
      if (!d) {
        root.append(
          el("div", "lc-hero", pickers),
          el(
            "div",
            "lc-layout",
            card(
              title(issue ? "Report unavailable" : "No candidate reports"),
              note(
                issue ||
                  "Save another passing test report for " +
                    deployment.workflow_name +
                    " using " +
                    deployment.suite_name +
                    ".",
              ),
              tools(
                link("View tests", "tests", "flask"),
                link("View deployment", "deployments/" + name, "deploy"),
              ),
            ),
            rulesCard(name, target.rules),
          ),
        );
        return;
      }
      const { detail, targets } = evidence(d);
      root.append(
        el(
          "section",
          "lc-summary",
          el("div", "lc-hero", pickers, checkPath(d, targets)),
          verdict(d, targets),
        ),
        el(
          "div",
          "lc-layout",
          detail,
          el("div", "lc-aside", impact(d), rulesCard(d.endpoint, d.rules)),
        ),
      );
    }

    function hide() {
      epoch++;
      if (modal.open) modal.close();
      modal.replaceChildren();
    }
    async function show(path = "", view = "preflight") {
      hide();
      const ticket = epoch;
      tab = view;
      active = path;
      error.textContent = "";
      root.replaceChildren(note("Loading launch control…"));
      try {
        if (path && !/^[a-z][a-z0-9-]{0,47}(?:\/[a-f0-9]{32})?$/.test(path))
          throw Error("Invalid launch address.");
        const [endpoint, id] = path.split("/");
        const index = await host.api("launches");
        if (ticket !== epoch) return;
        let partial = index.partial;
        const target = endpoint
          ? index.endpoints.find((t) => t.deployment.name === endpoint)
          : index.endpoints.find((t) => t.candidates.length) || index.endpoints[0];
        if (tab === "queue") {
          frame(index);
          root.append(queue(index));
        } else if (endpoint && !target) {
          throw Error("This endpoint is unavailable.");
        } else if (!target) {
          frame(index);
          root.append(
            card(
              title("No deployments yet"),
              note("Deploy a tested workflow to start checking future upgrades."),
              tools(
                link("Open deployments", "deployments", "deploy"),
                link("View tests", "tests", "flask"),
              ),
            ),
          );
        } else if (tab === "history") {
          const d = await host.api("launches/" + target.deployment.name);
          if (ticket !== epoch) return;
          frame(index);
          partial = d.partial;
          root.append(history(d));
        } else {
          const name = target.deployment.name,
            reportId = id || target.candidates[0]?.report_id;
          active = name + (reportId ? "/" + reportId : "");
          let d, issue;
          if (reportId) {
            try {
              d = await host.api("launches/" + name + "/preflight/" + reportId);
            } catch (e) {
              if (ticket !== epoch || e.name === "AbortError") return;
              issue = e.message;
            }
          }
          if (ticket !== epoch) return;
          frame(index, d);
          preflight(index, target, d, issue);
        }
        if (partial) root.append(note("Showing recent records only."));
      } catch (e) {
        if (ticket !== epoch || e.name === "AbortError") return;
        error.textContent = e.message;
        root.replaceChildren(
          el("h1", "", "Launch control"),
          error,
          tools(button("Retry", refresh), link("All launches", "launches", "back")),
        );
      }
    }
    return {
      show,
      hide,
      destroy() {
        hide();
        modal.remove();
        pending = null;
        root.replaceChildren();
      },
    };
  }
  window.StudioLaunches = Object.freeze({ create });
})();
