/* Fixed intervals use elapsed seconds. Render calendar days in the operator's time zone. */
(() => {
  "use strict";
  const { el, button, icon } = window.StudioUI;
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const dayLabel = new Intl.DateTimeFormat(undefined, { weekday: "short" });
  const stamp = (
    t,
    options = { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" },
  ) => (t == null ? "—" : new Date(t * 1000).toLocaleString(undefined, options));
  const uid = () =>
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
      b.toString(16).padStart(2, "0"),
    ).join("");
  const qty = (n, word) => n + " " + word + (n === 1 ? "" : "s");
  const closed = (s) => ["completed", "stopped"].includes(s.status);
  const cadence = (seconds) => {
    if (!seconds) return "Once";
    for (const [period, unit] of [
      [604800, "week"],
      [86400, "day"],
      [3600, "hour"],
      [60, "minute"],
      [1, "second"],
    ])
      if (seconds % period === 0)
        return seconds === period ? "Every " + unit : "Every " + qty(seconds / period, unit);
  };
  const title = (s) => s.endpoint + " · r" + s.revision;
  const badge = (status) =>
    el("span", "sc-badge sc-" + status, status[0].toUpperCase() + status.slice(1));
  const tools = (...items) => el("div", "rf-tools", ...items);
  const note = (t) => el("p", "sc-note", t);
  const field = (name, input) => el("label", "dp-field", el("span", "", name), input);
  const card = (title, ...children) =>
    el("section", "rf-card sc-card", el("h2", "", title), ...children);
  const head = (title, ...items) => el("header", "rf-head", el("h1", "", title), tools(...items));
  const label = (name, desc) =>
    el("span", "sc-label", el("strong", "", name), el("small", "", desc));
  const issue = () => {
    const p = el("p", "rf-alert");
    p.setAttribute("role", "alert");
    return p;
  };
  const slots = (upcoming) =>
    el(
      "ol",
      "sc-slots",
      ...upcoming.map((t) =>
        el(
          "li",
          "",
          el("strong", "", stamp(t, { hour: "numeric", minute: "2-digit", second: "2-digit" })),
          el(
            "span",
            "",
            stamp(t, { weekday: "short", day: "numeric", month: "short", year: "numeric" }),
          ),
        ),
      ),
    );
  const localInput = (date) =>
    new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);

  function create(host) {
    const root = document.querySelector('[data-panel="schedules"]');
    const modal = el("dialog", "sc-dialog");
    document.body.append(modal);
    let epoch = 0,
      timer,
      route,
      category = "All",
      selectedDay = null,
      keyword = "";
    const go = (path) => host.selectView(path ? "schedules/" + path : "schedules");
    const back = () => button("All schedules", () => go(), "rf-link dp-back", "back");
    const write = host.canOperate();
    const post = (suffix, data) =>
      host.api("schedules" + suffix, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      });
    const refresh = () =>
      button("Refresh schedules", () => show(route), "button secondary", "refresh", true);

    // Keep the same key after a dropped response until the operator changes the request.
    let pending;
    function confirm(title, message, content, action, path, body, done) {
      const ticket = epoch;
      const error = issue();
      const submit = button(
        action,
        async () => {
          if (submit.disabled) return;
          const signature = JSON.stringify([path, body]);
          if (pending?.signature !== signature) pending = { signature, key: uid() };
          submit.disabled = cancel.disabled = true;
          error.textContent = "";
          try {
            const s = await post(path, { ...body, request_key: pending.key });
            if (epoch !== ticket) return;
            pending = null;
            modal.close();
            done(s);
          } catch (e) {
            if (epoch === ticket)
              error.textContent = e.message || "Could not confirm the change. Try again.";
          } finally {
            submit.disabled = cancel.disabled = false;
          }
        },
        "button primary",
        "check",
      );
      const cancel = button("Cancel", () => modal.close());
      modal.oncancel = (e) => {
        if (submit.disabled) e.preventDefault();
      };
      modal.setAttribute("aria-label", title);
      modal.replaceChildren(
        el("h2", "", title),
        note(message),
        ...content,
        error,
        tools(cancel, submit),
      );
      modal.showModal();
      cancel.focus();
    }

    function calendar(data, changed) {
      const day = new Date(data.server_time * 1000);
      day.setHours(0, 0, 0, 0);
      const days = Array.from({ length: 8 }, (_, i) => {
        const d = new Date(day);
        d.setDate(d.getDate() + i);
        return d.getTime() / 1000;
      });
      if (!days.slice(0, 7).includes(selectedDay)) selectedDay = null;
      const counts = new Map(
        data.schedules.map((s) => {
          const buckets = Array(7).fill(0);
          if (s.status === "scheduled" && s.next_at != null) {
            // A backlog produces one run at the latest due slot, then resumes its cadence.
            const elapsed = Math.max(0, data.server_time - s.next_at);
            const missed = s.interval_seconds ? Math.floor(elapsed / s.interval_seconds) : 0;
            for (let i = 0; i < s.max_runs - s.dispatched; i++) {
              const next = Math.max(
                data.server_time,
                s.next_at + (missed + i) * s.interval_seconds,
              );
              const slot = days.findIndex((t, j) => t <= next && days[j + 1] > next);
              if (slot >= 0) buckets[slot]++;
            }
          }
          return [s.id, buckets];
        }),
      );
      const row = el("div", "sc-week");
      const totals = days
        .slice(0, 7)
        .map((_, i) => [...counts.values()].reduce((a, c) => a + c[i], 0));
      const max = Math.max(1, ...totals);
      const all = button("Show all days", () => select(null), "rf-link");
      function select(t, notify = true) {
        selectedDay = t;
        all.disabled = t == null;
        Array.from(row.children).forEach((item, i) =>
          item.setAttribute("aria-pressed", t === days[i]),
        );
        if (notify) changed();
      }
      for (const [i, total] of totals.entries()) {
        const when = days[i];
        const cell = button(
          "Filter " + stamp(when),
          () => select(selectedDay === when ? null : when),
          "sc-day",
        );
        cell.setAttribute(
          "aria-label",
          stamp(when, { month: "long", day: "numeric" }) + " · " + qty(total, "planned run"),
        );
        const bar = el("span", "");
        bar.style.width = (100 * total) / max + "%";
        cell.replaceChildren(
          el("small", "", i === 0 ? "Today" : dayLabel.format(when * 1000)),
          el("b", "", stamp(when, { day: "numeric" })),
          el("span", "sc-bar", bar),
          el("small", "", qty(total, "run")),
        );
        row.append(cell);
      }
      const heading = el("div", "rf-title", el("h2", "", "Next seven days"), all);
      const panel = el(
        "section",
        "rf-card sc-card sc-calendar",
        heading,
        row,
        note("Planned times in " + zone + ". Counts assume every run starts on time."),
      );
      select(selectedDay, false);
      return {
        panel,
        includes: (s) => selectedDay == null || counts.get(s.id)[days.indexOf(selectedDay)] > 0,
      };
    }

    function list(data) {
      const create =
        write && data.enabled
          ? button("New schedule", () => go("new"), "button primary", "plus")
          : null;
      root.replaceChildren(head("Schedules", refresh(), create));
      if (!data.enabled)
        root.append(
          note(
            "This identity provider cannot authorize unattended runs. Existing schedules cannot start new runs.",
          ),
        );
      if (!data.schedules.length) {
        root.append(
          el(
            "section",
            "rf-card dp-start",
            el("div", "rf-emblem", icon("calendar")),
            el("h2", "", "Run an endpoint on a schedule"),
            note(
              "Choose a tested deployment, enter a prompt and set a start time. The server dispatches each run, even with Studio closed in your browser.",
            ),
            button(
              "View deployments",
              () => host.selectView("deployments"),
              "button secondary",
              "deploy",
            ),
          ),
        );
        return;
      }
      const search = el("input", "sc-query");
      search.type = "search";
      search.placeholder = "Find a schedule";
      search.setAttribute("aria-label", "Find a schedule");
      search.value = keyword;
      search.oninput = () => {
        keyword = search.value;
        render();
      };
      const table = el("div", "sc-table");
      const filters = el("div", "rf-filters");
      for (const f of ["All", "Scheduled", "Paused", "Blocked", "Finished"])
        filters.append(
          button(
            f,
            () => {
              category = f;
              render();
            },
            "",
          ),
        );
      const week = calendar(data, render);
      function render() {
        for (const f of filters.children)
          f.setAttribute("aria-pressed", f.textContent === category);
        const shown = data.schedules.filter(
          (s) =>
            (category === "All" ||
              (category === "Finished" ? closed(s) : s.status === category.toLowerCase())) &&
            (s.name + " " + s.endpoint + " " + s.owner)
              .toLowerCase()
              .includes(keyword.trim().toLowerCase()) &&
            week.includes(s),
        );
        const order = { blocked: 0, scheduled: 1, paused: 2, completed: 3, stopped: 3 };
        shown.sort(
          (a, b) =>
            order[a.status] - order[b.status] ||
            (a.next_at ?? Infinity) - (b.next_at ?? Infinity) ||
            b.created - a.created,
        );
        table.replaceChildren(
          ...shown.map((s) => {
            const b = button(s.name, () => go(s.id), "sc-entry");
            b.replaceChildren(
              el("span", "rf-emblem", icon(s.interval_seconds ? "repeat" : "clock")),
              label(s.name, title(s)),
              badge(s.status),
              label(cadence(s.interval_seconds), s.dispatched + " of " + s.max_runs + " sent"),
              label(
                s.status === "scheduled"
                  ? stamp(s.next_at)
                  : s.requires_rebind
                    ? "Review revision"
                    : "—",
                "Next run",
              ),
              icon("right"),
            );
            return b;
          }),
        );
        if (!shown.length) table.append(el("p", "rf-empty", "No schedules match these filters."));
      }
      render();
      root.append(
        week.panel,
        el(
          "section",
          "rf-card sc-list",
          el("header", "rf-title", el("h2", "", "All schedules"), search),
          filters,
          table,
        ),
      );
    }

    function editor(data, endpoints, slug) {
      root.replaceChildren(back(), head("New schedule"));
      if (!write || !data.enabled) {
        root.append(
          note(
            "Creating schedules requires an authorized operator and a supported identity source.",
          ),
        );
        return;
      }
      const targets = endpoints.deployments.filter((d) => !d.paused);
      if (!targets.length || (slug && !targets.some((d) => d.name === slug))) {
        root.append(
          card(
            "Choose an active endpoint",
            note("Publish a tested workflow or resume a paused deployment before scheduling."),
            tools(
              button(
                "View deployments",
                () => host.selectView("deployments"),
                "button primary",
                "deploy",
              ),
            ),
          ),
        );
        return;
      }
      const name = el("input", "");
      name.required = true;
      name.maxLength = 80;
      name.placeholder = "Monday briefing";
      const target = el("select", "");
      for (const d of targets)
        target.add(
          new Option(d.name + " · " + d.workflow_name + " v" + d.workflow_version, d.name),
        );
      if (slug) target.value = slug;
      const chosen = () => targets.find((d) => d.name === target.value);
      const prompt = el("textarea", "");
      prompt.required = true;
      prompt.maxLength = 4000;
      prompt.rows = 5;
      prompt.placeholder = "Enter the input to send on each run";
      const start = el("select", "");
      start.add(new Option("Now", "now"));
      start.add(new Option("At a specific time", "later"));
      const when = el("input", "");
      when.type = "datetime-local";
      when.value = localInput(new Date(data.server_time * 1000 + 3600000));
      const dateField = field("Start time", when);
      const frequency = el("select", "");
      for (const [v, t] of [
        ["0", "Once"],
        ["3600", "Hourly"],
        ["86400", "Daily"],
        ["604800", "Weekly"],
        ["custom", "Custom interval"],
      ])
        frequency.add(new Option(t, v));
      const number = (min, max, value) => {
        const i = el("input", "");
        i.type = "number";
        i.min = min;
        i.max = max;
        i.step = 1;
        i.value = value;
        i.required = true;
        return i;
      };
      const minutes = number(1, 43200, 30);
      const custom = field("Minutes between runs", minutes);
      const limit = number(2, 100, 5);
      const repeats = field("Total runs", limit);
      const error = issue();
      const submit = el("button", "button primary", icon("calendar"), "Review schedule");
      submit.type = "submit";
      const summary = el("section", "rf-card sc-card sc-preview");
      const form = el(
        "form",
        "rf-card sc-card sc-form",
        el("h2", "", "Request"),
        field("Schedule name", name),
        field("Endpoint", target),
        field("Task prompt", prompt),
        el("h2", "", "Timing"),
        el("div", "sc-pair", field("Start", start), field("Frequency", frequency)),
        dateField,
        el("div", "sc-pair", custom, repeats),
        note(
          "Times use " +
            zone +
            ". Daily and weekly intervals are fixed durations. Local times can shift at daylight saving changes.",
        ),
        error,
        tools(
          button("Cancel", () => go()),
          submit,
        ),
      );
      const build = () => ({
        name: name.value.trim(),
        endpoint: target.value,
        expected_revision: chosen().revision,
        prompt: prompt.value.trim(),
        start_at: start.value === "later" ? new Date(when.value).getTime() / 1000 : null,
        interval_seconds:
          frequency.value === "custom" ? Number(minutes.value) * 60 : Number(frequency.value),
        max_runs: frequency.value === "0" ? 1 : Number(limit.value),
      });
      const opened = performance.now();
      function update() {
        name.setCustomValidity(name.value.trim() ? "" : "Enter a schedule name.");
        prompt.setCustomValidity(prompt.value.trim() ? "" : "Enter a task prompt.");
        dateField.hidden = when.disabled = start.value === "now";
        when.required = !when.disabled;
        custom.hidden = minutes.disabled = frequency.value !== "custom";
        repeats.hidden = limit.disabled = frequency.value === "0";
        custom.parentElement.hidden = repeats.hidden;
        const values = build();
        const now = data.server_time + (performance.now() - opened) / 1000;
        const t = values.start_at ?? now;
        when.setCustomValidity(
          !when.disabled &&
            when.value &&
            (!Number.isFinite(t) || localInput(new Date(t * 1000)) !== when.value)
            ? "That local time does not exist. Choose another start time."
            : !when.disabled && (t < now - 60 || t > now + 365 * 86400)
              ? "Choose a start time within the next year."
              : "",
        );
        const valid =
          (when.disabled || when.validity.valid) &&
          (minutes.disabled || minutes.validity.valid) &&
          (limit.disabled || limit.validity.valid);
        const times = valid
          ? Array.from(
              { length: Math.min(5, values.max_runs) },
              (_, i) => t + i * values.interval_seconds,
            )
          : [];
        summary.replaceChildren(
          el("p", "sc-cap", icon("clock"), "Schedule preview"),
          el("h2", "", chosen().name),
          note(
            chosen().workflow_name +
              " · v" +
              chosen().workflow_version +
              " · revision " +
              chosen().revision,
          ),
          valid
            ? el(
                "div",
                "sc-count",
                qty(values.max_runs, "request") + " · " + cadence(values.interval_seconds),
              )
            : "",
          times.length ? slots(times) : note("Choose a valid start time and interval."),
          note("Times in " + zone + ". Review the final times before saving."),
          note(
            "Changing the endpoint revision blocks future dispatches until you review the change.",
          ),
          chosen().requires_agents
            ? el("p", "sc-caution", "Server agents may use paid providers or tools on every run.")
            : "",
        );
      }
      form.oninput = update;
      form.onchange = update;
      form.onsubmit = async (event) => {
        event.preventDefault();
        if (submit.disabled) return;
        const values = build(),
          ticket = epoch;
        error.textContent = "";
        submit.disabled = true;
        try {
          const plan = await post("/preview", values);
          if (epoch !== ticket || JSON.stringify(build()) !== JSON.stringify(values)) return;
          confirm(
            "Review schedule",
            values.name +
              " will send " +
              qty(values.max_runs, "request") +
              " to " +
              target.value +
              " · revision " +
              values.expected_revision +
              ".",
            [
              label(
                plan.workflow_name + " · v" + plan.workflow_version,
                cadence(values.interval_seconds) + " · " + zone,
              ),
              el("pre", "sc-prompt", values.prompt),
              slots(plan.preview),
              note(
                values.start_at == null
                  ? "The first request starts as soon as you create this schedule."
                  : "Missed intervals are combined into one request when Studio restarts.",
              ),
              ...(plan.requires_agents
                ? [
                    el(
                      "p",
                      "sc-caution",
                      "These requests can call tools or incur provider charges.",
                    ),
                  ]
                : []),
            ],
            "Create schedule",
            "",
            values,
            (s) => go(s.id),
          );
        } catch (e) {
          if (ticket === epoch) error.textContent = e.message;
        } finally {
          submit.disabled = false;
        }
      };
      root.append(el("div", "rf-split", form, summary));
      update();
    }

    function detail(s) {
      const ticket = epoch;
      const error = issue();
      const controls = tools();
      const change = async (action) => {
        const payload = { action, base_version: s.version };
        const extra = [];
        const verb = action[0].toUpperCase() + action.slice(1);
        let message = {
          stop: "Stop all future requests permanently. Previously dispatched runs continue.",
          pause: "Suspend future requests. Previously dispatched runs continue.",
          resume:
            "Resume this schedule. If a run is due it can start immediately. Missed intervals are combined into one request.",
        }[action];
        if (action === "rebind") {
          try {
            const { deployment: d } = await host.api("deployments/" + s.endpoint);
            if (ticket !== epoch) return;
            if (d.paused)
              throw Error("Resume this endpoint in Deployments, then review its revision.");
            payload.expected_revision = d.revision;
            message =
              "You will take ownership of future requests to " +
              s.endpoint +
              ". " +
              (s.status === "paused"
                ? "The schedule will remain paused."
                : "A due request can start immediately.");
            extra.push(
              label(
                "Current pin",
                s.workflow_name + " · v" + s.workflow_version + " · r" + s.revision,
              ),
              label("New pin", d.workflow_name + " · v" + d.workflow_version + " · r" + d.revision),
              el("pre", "sc-prompt", s.prompt),
            );
            if (d.requires_agents)
              extra.push(el("p", "sc-caution", "Server agents may incur charges on every run."));
          } catch (e) {
            if (ticket === epoch) error.textContent = e.message;
            return;
          }
        }
        if (action === "resume" && s.requires_agents)
          extra.push(el("p", "sc-caution", "Server agents may incur charges on every run."));
        confirm(verb + " schedule", message, extra, "Confirm " + action, "/" + s.id, payload, () =>
          show(s.id),
        );
      };
      if (write && !closed(s)) {
        if (s.enabled && s.requires_rebind)
          controls.append(
            button("Review revision", () => change("rebind"), "button primary", "compare"),
          );
        if (s.status !== "paused")
          controls.append(
            button("Pause schedule", () => change("pause"), "button secondary", "pause"),
          );
        else if (s.enabled && !s.requires_rebind)
          controls.append(
            button("Resume schedule", () => change("resume"), "button primary", "run"),
          );
        controls.append(button("Stop schedule", () => change("stop"), "button secondary", "stop"));
      }
      const dispatched = el("div", "sc-progress", el("span", ""));
      dispatched.firstChild.style.width = (s.dispatched / s.max_runs) * 100 + "%";
      const summary = el(
        "section",
        "rf-card sc-card",
        el("div", "rf-title", el("h2", "", title(s)), badge(s.status)),
        label(s.workflow_name + " · v" + s.workflow_version, "Owner · " + s.owner),
        note(
          cadence(s.interval_seconds) +
            " · " +
            s.dispatched +
            " of " +
            s.max_runs +
            " requests dispatched",
        ),
        dispatched,
        s.skipped
          ? note(
              qty(s.skipped, "missed interval") +
                " skipped. Skipped intervals do not reduce the number of requests remaining.",
            )
          : null,
        s.reason ? el("p", "sc-caution", s.reason) : null,
        el("pre", "sc-prompt", s.prompt),
        tools(
          button(
            "View deployment",
            () => host.selectView("deployments/" + s.endpoint),
            "small-button",
            "deploy",
          ),
          button(
            "View health",
            () => host.selectView("monitoring/" + s.endpoint),
            "small-button",
            "pulse",
          ),
        ),
      );
      const upcoming = card(
        closed(s) ? "Schedule summary" : "Upcoming runs",
        note("Created " + stamp(s.created) + " by " + s.author + " · " + zone),
        closed(s)
          ? note(
              s.status === "stopped"
                ? "No new requests will be sent."
                : "Every request was dispatched. Check individual results below.",
            )
          : s.status === "scheduled"
            ? slots(s.preview)
            : note("No new requests while " + s.status + "."),
        controls,
      );
      const events = card("Run history");
      if (!s.occurrences.length) events.append(note("No requests dispatched yet."));
      for (const r of s.occurrences) {
        const inspect = async () => {
          try {
            await host.inspect(r.run_id);
          } catch (e) {
            if (ticket === epoch) error.textContent = e.message;
          }
        };
        const row = el(
          "div",
          "sc-event",
          label(
            "Run " + r.number + " · r" + r.revision,
            "Due " + stamp(r.scheduled_at) + (r.skipped ? " · " + r.skipped + " skipped" : ""),
          ),
          badge(r.status),
          note("Sent " + stamp(r.dispatched_at)),
          r.run_id ? button("Inspect run", inspect, "small-button", "right") : null,
        );
        events.append(row);
      }
      const focus = root.contains(document.activeElement) ? document.activeElement : null;
      const actionIndex = [...root.querySelectorAll("button")].indexOf(focus);
      root.replaceChildren(
        back(),
        head(s.name, refresh()),
        error,
        el("div", "rf-split", summary, upcoming),
        events,
      );
      if (focus) [...root.querySelectorAll("button")][actionIndex]?.focus({ preventScroll: true });
      const active = s.occurrences.some((r) => r.status === "running" || r.status === "queued");
      if (!active && closed(s)) return;
      const delay = active
        ? 1400
        : s.status === "scheduled"
          ? Math.min(30000, Math.max(2500, (s.next_at - Date.now() / 1000) * 1000 + 500))
          : 30000;
      async function follow() {
        if (ticket !== epoch) return;
        if (document.hidden || document.querySelector("dialog[open]")) {
          timer = setTimeout(follow, 4000);
          return;
        }
        try {
          const current = await host.api("schedules/" + s.id);
          if (ticket !== epoch) return;
          if (modal.open) {
            timer = setTimeout(follow, 4000);
            return;
          }
          detail(current);
        } catch (e) {
          if (ticket === epoch) error.textContent = "Refresh to reconnect. " + e.message;
        }
      }
      timer = setTimeout(follow, delay);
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
      route = path;
      root.replaceChildren(note("Loading schedules…"));
      try {
        if (!path) {
          const data = await host.api("schedules");
          if (ticket === epoch) list(data);
        } else if (/^new(\/[a-z0-9-]+)?$/.test(path)) {
          const [data, endpoints] = await Promise.all([
            host.api("schedules"),
            host.api("deployments"),
          ]);
          if (ticket === epoch) editor(data, endpoints, path.split("/")[1]);
        } else if (/^[a-f0-9]{32}$/.test(path)) {
          const data = await host.api("schedules/" + path);
          if (ticket === epoch) detail(data);
        } else throw Error("Invalid schedule address.");
      } catch (e) {
        if (ticket === epoch)
          root.replaceChildren(
            back(),
            head("Schedules", refresh()),
            el("p", "rf-alert", e.message),
          );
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
  window.StudioSchedules = { create };
})();
