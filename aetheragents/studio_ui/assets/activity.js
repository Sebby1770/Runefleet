/* Inspect the same workspace-scoped, redacted audit metadata in the timeline and in exports. */
(() => {
  "use strict";
  const { el, button, icon, download } = window.StudioUI;
  const periods = {
    24: "Last 24 hours",
    168: "Last 7 days",
    720: "Last 30 days",
    2160: "Last 90 days",
  };
  const symbols = {
    blueprint: "builder",
    package: "package",
    batch: "combine",
    deployment: "deploy",
    run: "run",
    health: "pulse",
    launch: "launch",
    rehearsal: "rehearsal",
    experiment: "experiment",
    test_suite: "flask",
    test_report: "checklist",
    schedule: "calendar",
    review: "check",
    discussion: "brief",
    admission: "signal",
  };
  const labels = {
    "blueprint.published": "Workflow published",
    "batch.created": "Batch submitted",
    "deployment.promote": "Version promoted",
    "deployment.rollback": "Version rolled back",
    "deployment.pause": "Endpoint paused",
    "deployment.resume": "Endpoint resumed",
    "deployment.run": "Endpoint called",
    "launch.rules": "Launch rules updated",
    "launch.request": "Promotion requested",
    "launch.approve": "Promotion approved",
    "launch.reject": "Promotion rejected",
    "launch.withdraw": "Request withdrawn",
    "health.policy": "Monitoring policy updated",
    "health.acknowledge": "Incident acknowledged",
    "health.resolve": "Incident resolved",
    "rehearsal.created": "Rehearsal started",
    "experiment.created": "Experiment started",
    "experiment.report": "Test report created",
    "run.created": "Run submitted",
    "admission.paused": "New runs paused",
    "admission.open": "New runs allowed",
    "discussion.start": "Discussion started",
    "discussion.reply": "Reply posted",
    "discussion.resolve": "Discussion resolved",
    "discussion.reopen": "Discussion reopened",
    "schedule.pause": "Schedule paused",
    "schedule.resume": "Schedule resumed",
    "schedule.stop": "Schedule stopped",
    "schedule.rebind": "Schedule rebound",
  };
  const destinations = {
    deployments: "Open deployment",
    monitoring: "Open monitoring",
    launches: "Open launch control",
    packages: "Open package",
    schedules: "Open schedule",
    runs: "Inspect run",
    rehearsals: "Open rehearsal",
    experiments: "Open experiment",
    batches: "Open batch",
    tests: "Open test report",
    review: "Open review",
  };
  const title = (name) => name.replace(/[._]/g, " ").replace(/^./, (ch) => ch.toUpperCase());
  const actionName = (event) => labels[event.action] || title(event.action);
  const num = (n) => n.toLocaleString();
  const eventsText = (n) => num(n) + (n === 1 ? " event" : " events");
  const date = (seconds) => new Date(seconds * 1000);
  const local = (at, format) => date(at).toLocaleString(undefined, format);
  const tiny = (at) =>
    local(at, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  function timeAt(bucket, at) {
    const span = bucket.end - bucket.start;
    if (span >= 60) return tiny(at);
    return local(at, span >= 1 ? mono : { ...mono, fractionalSecondDigits: 3 });
  }
  const range = (bucket) => timeAt(bucket, bucket.start) + " – " + timeAt(bucket, bucket.end);
  const mono = { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" };

  const localDay = new Intl.DateTimeFormat(undefined, { dateStyle: "full" });
  const localTime = new Intl.DateTimeFormat(undefined, mono);

  function create(host) {
    const root = document.querySelector('[data-panel="activity"]');
    const error = el("div", "rf-alert");
    error.setAttribute("role", "alert");
    const status = el("div", "sr-only");
    status.setAttribute("role", "status");
    const refresh = button(
      "Refresh activity",
      () => load({ fresh: true }),
      "button secondary",
      "refresh",
      true,
    );
    const save = button("Export JSON", exportActivity, "button primary", "download");
    const header = el(
      "header",
      "rf-head",
      el("h1", "", "Workspace activity"),
      el("div", "rf-tools", refresh, save),
    );
    const hero = el("section", "ac-hero");
    const summary = el("div", "ac-summary");
    const chart = el("div", "ac-chart");
    const controls = el("div", "ac-controls");
    const filter = el("div", "rf-card ac-filter");
    const indicator = el("div", "ac-indicator");
    const content = el("div", "ac-content");
    const stream = el("section", "rf-card ac-stream");
    const inspector = el("aside", "rf-card ac-inspector");
    inspector.setAttribute("aria-label", "Event details");
    inspector.id = "ac-inspector";
    inspector.tabIndex = -1;
    inspector.onkeydown = (e) => {
      if (e.key === "Escape") selected?.focus();
    };
    const note = el("div", "ac-note");
    const small = matchMedia("(max-width: 1050px)");
    const fields = {};
    let page, selected, ticket, timer;

    const period = el("select", "ac-period");
    period.setAttribute("aria-label", "Activity window");
    for (const [key, value] of Object.entries(periods)) period.add(new Option(value, key));
    period.onchange = () => load({ fresh: true });
    const fit = button(
      "Fit activity",
      () => {
        fit.setAttribute("aria-pressed", String(fit.getAttribute("aria-pressed") !== "true"));
        load();
      },
      "ac-fit",
      "fit",
    );
    fit.title = "Fit chart to the earliest and latest activity in this window";
    const search = el("input");
    search.type = "search";
    search.placeholder = "Search activity";
    search.setAttribute("aria-label", "Search activity");
    search.maxLength = 160;
    search.oninput = () => {
      cancel();
      save.disabled = true;
      timer = setTimeout(() => load(), 250);
    };
    search.onkeydown = (e) => {
      if (e.key === "Enter") load();
    };
    const reset = button(
      "Clear filters",
      () => {
        search.value = "";
        for (const f of Object.values(fields)) f.value = "";
        load();
      },
      "rf-link",
      "close",
    );
    controls.append(el("label", "ac-search", icon("keywords"), search));
    for (const key of ["family", "action", "actor", "endpoint"]) {
      const select = el("select");
      select.setAttribute("aria-label", "Filter by " + key);
      select.onchange = () => {
        if (key === "family") fields.action.value = "";
        load();
      };
      fields[key] = select;
      controls.append(select);
    }
    filter.append(controls, indicator);
    hero.append(summary, chart);
    root.replaceChildren(header, status, error, hero, filter, note, content);
    small.addEventListener("change", positionInspector);

    function syncFilters() {
      const choices = {
        family: page.families,
        action: page.actions,
        actor: page.actors,
        endpoint: page.endpoints,
      };
      for (const [key, values] of Object.entries(choices)) {
        const field = fields[key],
          current = field.value;
        const options = [new Option(key === "family" ? "All families" : "All " + key + "s", "")];
        const list = values.filter(
          (value) =>
            key !== "action" || !fields.family.value || value.split(".")[0] === fields.family.value,
        );
        if (current && !list.includes(current)) list.unshift(current);
        for (const value of list)
          options.push(new Option(key === "family" ? title(value) : value, value));
        field.replaceChildren(...options);
        field.value = current;
      }
      const active =
        search.value.trim() || Object.values(fields).some((f) => f.value) || page.bucket != null;
      indicator.replaceChildren(
        el(
          "span",
          "",
          num(page.events.length) + " of " + eventsText(page.total) + " · Newest first",
        ),
      );
      if (page.bucket != null)
        indicator.append(
          button(range(page.buckets[page.bucket]), () => load(), "ac-chip", "close"),
        );
      if (active) indicator.append(reset);
      note.textContent = page.partial
        ? "Showing matches within the latest 2,000 audit entries. Choose a shorter window for a more focused view."
        : "";
    }

    function drawChart() {
      const focus = document.activeElement;
      summary.replaceChildren(
        el("div", "ac-overline", icon("activity"), "Recorded events"),
        el("strong", "", num(page.total)),
        el(
          "span",
          "",
          page.bucket != null
            ? "Selected interval"
            : num(page.families.length) +
                (page.families.length === 1 ? " family · " : " families · ") +
                num(page.actors.length) +
                (page.actors.length === 1 ? " actor" : " actors"),
        ),
        period,
      );
      const bars = el("div", "ac-bars");
      bars.setAttribute("role", "group");
      bars.setAttribute("aria-label", "Filter by time interval");
      const buckets = page.buckets;
      const peak = Math.max(1, ...buckets.map((b) => b.count));
      const idle =
        page.bucket == null
          ? "Select a bar to narrow the timeline"
          : "Select the highlighted bar to clear";
      const preview = el("span", "", idle);
      buckets.forEach((b, i) => {
        const text = range(b) + " · " + eventsText(b.count);
        const active = page.bucket === i;
        const bar = button("", () => load({ bucket: active ? null : i, focusBar: i }), "ac-bar");
        bar.setAttribute("aria-label", text);
        bar.setAttribute("aria-pressed", String(active));
        bar.disabled = !active && !b.count;
        const fill = el("span");
        fill.style.height = b.count ? Math.max(7, (100 * b.count) / peak) + "%" : "3px";
        bar.append(fill);
        bar.onfocus = bar.onpointerenter = () => {
          preview.textContent = text;
        };
        bar.onblur = bar.onpointerleave = () => {
          preview.textContent = idle;
        };
        bars.append(bar);
      });
      const bucket = buckets[0];
      chart.replaceChildren(
        el("div", "ac-axis", preview, fit),
        bars,
        el(
          "div",
          "ac-axis",
          el("span", "", timeAt(bucket, bucket.start)),
          el("span", "", timeAt(bucket, buckets.at(-1).end)),
        ),
      );
      if (focus === period || focus === fit) focus.focus({ preventScroll: true });
    }

    function badge(event) {
      const badge = el("span", "ac-badge", icon(symbols[event.family] || "activity"));
      badge.dataset.family = event.family;
      return badge;
    }
    function positionInspector() {
      if (!selected && !small.matches && page?.events.length) {
        const row = stream.querySelector(".ac-row");
        if (row) inspect(row, page.events[0]);
        return;
      }
      if (!selected) return;
      if (small.matches) selected.after(inspector);
      else content.append(inspector);
    }
    function inspect(row, event) {
      selected?.setAttribute("aria-pressed", "false");
      selected?.removeAttribute("aria-controls");
      row.setAttribute("aria-controls", inspector.id);
      selected = row;
      row.setAttribute("aria-pressed", "true");
      const data = el("dl");
      const item = (label, text) => data.append(el("dt", "", label), el("dd", "", text));
      item("Action", el("code", "", event.action));
      item("Actor", event.actor);
      item("Subject", el("code", "", event.subject));
      if (event.endpoint) item("Endpoint", event.endpoint);
      item("Recorded", el("time", "", date(event.at).toISOString()));
      const actions = el("div", "ac-actions");
      if (event.route) {
        const [panel, key] = event.route.split("/");
        actions.append(
          button(
            destinations[panel],
            async () => {
              try {
                if (panel === "runs") await host.inspect(key);
                else host.selectView(event.route);
              } catch (e) {
                if (e.name !== "AbortError") error.textContent = e.message;
              }
            },
            "button primary",
            panel === "runs" ? "run" : "arrow",
          ),
        );
      }
      if (event.endpoint && !fields.endpoint.value)
        actions.append(
          button(
            "Filter by endpoint",
            () => {
              fields.endpoint.value = event.endpoint;
              load();
            },
            "button secondary",
            "deploy",
          ),
        );
      if (!fields.actor.value)
        actions.append(
          button(
            "Filter by actor",
            () => {
              fields.actor.value = event.actor;
              load();
            },
            "button secondary",
            "activity",
          ),
        );
      inspector.replaceChildren(
        el("div", "ac-caption", "Event details", el("code", "", "#" + event.id)),
        el("h3", "", badge(event), actionName(event)),
        data,
        actions,
      );
      positionInspector();
    }
    function drawStream(focusIndex) {
      const prior = selected?.dataset.id;
      if (focusIndex == null) {
        inspector.remove();
        content.replaceChildren(stream);
        stream.replaceChildren();
        selected = null;
      } else {
        stream.querySelector(".ac-more")?.remove();
      }
      if (!page.total) {
        stream.classList.add("ac-empty");
        stream.append(
          icon("history"),
          el("h2", "", page.sampled ? "No matching events" : "No recorded activity"),
          el(
            "p",
            "",
            page.sampled
              ? "Try another time interval or clear your filters."
              : "Choose a longer window or check again after the next workspace change.",
          ),
        );
        return;
      }
      stream.classList.remove("ac-empty");
      let first;
      let day = focusIndex ? localDay.format(date(page.events[focusIndex - 1].at)) : null;
      for (const event of page.events.slice(focusIndex ?? 0)) {
        const label = localDay.format(date(event.at));
        if (day !== label) {
          stream.append(el("h2", "ac-date", label));
          day = label;
        }
        const row = button(
          "",
          (click) => {
            if (small.matches && selected === row) {
              row.setAttribute("aria-pressed", "false");
              row.removeAttribute("aria-controls");
              selected = null;
              inspector.remove();
            } else {
              inspect(row, event);
              if (click.detail === 0) inspector.focus();
            }
          },
          "ac-row",
        );
        row.dataset.id = event.id;
        row.setAttribute("aria-pressed", "false");
        const subject =
          event.endpoint && !event.subject.startsWith(event.endpoint + "@")
            ? event.endpoint + " · " + event.subject
            : event.subject;
        row.append(
          el("time", "", localTime.format(date(event.at))),
          badge(event),
          el("span", "ac-copy", el("strong", "", actionName(event)), el("code", "", subject)),
          el("span", "ac-actor", event.actor),
          icon("right"),
        );
        stream.append(row);
        first ??= { row, event };
        if (row.dataset.id === prior) inspect(row, event);
      }
      if (!selected && !small.matches) inspect(first.row, first.event);
      if (page.next_before != null)
        stream.append(
          button(
            "Load more events",
            () => load({ more: true, bucket: page.bucket }),
            "button secondary ac-more",
            "down",
          ),
        );
      if (focusIndex != null) first?.row.focus();
    }

    function cancel() {
      clearTimeout(timer);
      ticket?.abort();
    }
    function parameters(fresh, bucket) {
      const params = new URLSearchParams({ hours: period.value });
      if (fit.getAttribute("aria-pressed") === "true") params.set("fit", true);
      if (!fresh && page) params.set("as_of", page.as_of);
      if (bucket != null) params.set("bucket", bucket);
      if (search.value.trim()) params.set("q", search.value.trim());
      for (const [key, f] of Object.entries(fields)) if (f.value) params.set(key, f.value);
      return params;
    }

    async function load({ fresh = false, more = false, bucket = null, focusBar } = {}) {
      cancel();
      const { signal } = (ticket = new AbortController());
      const params = parameters(fresh, bucket);
      const hash =
        "#activity" + (fields.endpoint.value ? "/endpoint/" + fields.endpoint.value : "");
      if (location.hash !== hash) history.replaceState(null, "", hash);
      if (more) params.set("before", page.next_before);
      save.disabled = true;
      error.replaceChildren();
      status.textContent = "Loading activity";
      content.setAttribute("aria-busy", "true");
      try {
        const result = await host.api("activity?" + params, { signal });
        if (signal.aborted) return;
        const focusIndex = more ? page.events.length : null;
        if (more) {
          if (page.total !== result.total || !result.events.length)
            throw new Error("Activity changed. Refresh to load more events.");
          result.events = [...page.events, ...result.events];
        }
        page = { ...result, bucket };
        syncFilters();
        drawChart();
        drawStream(focusIndex);
        status.textContent = eventsText(page.total) + " found";
        if (focusBar != null) chart.querySelectorAll(".ac-bar")[focusBar]?.focus();
        save.disabled = !page.total;
      } catch (e) {
        if (signal.aborted || e.name === "AbortError") return;
        page = selected = null;
        content.replaceChildren();
        chart.replaceChildren();
        summary.replaceChildren(period);
        indicator.replaceChildren(reset);
        note.textContent = status.textContent = "";
        error.replaceChildren(
          e.message,
          " ",
          button("Retry", () => load({ fresh: true }), "rf-link", "refresh"),
        );
      } finally {
        if (!signal.aborted) content.removeAttribute("aria-busy");
      }
    }

    async function exportActivity() {
      cancel();
      const { signal } = (ticket = new AbortController());
      save.disabled = true;
      error.replaceChildren();
      const { as_of, hours, bucket, buckets, partial, total, next_before } = page;
      const events = page.events.slice();
      let cursor = next_before;
      const params = parameters(false, bucket);
      params.set("limit", 100);
      try {
        while (cursor != null) {
          status.textContent = "Preparing export · " + eventsText(events.length);
          params.set("before", cursor);
          const result = await host.api("activity?" + params, { signal });
          if (signal.aborted) return;
          events.push(...result.events);
          cursor = result.next_before;
          if (!result.events.length || result.total !== total || events.length > total) break;
        }
        if (
          events.length !== total ||
          new Set(events.map((e) => e.id)).size !== total ||
          cursor != null
        )
          throw new Error("Activity changed. Refresh to export again.");
        const interval = bucket == null ? undefined : buckets[bucket];
        const data = {
          workspace: host.identity.workspace,
          as_of,
          hours,
          interval,
          partial,
          total,
          events,
        };
        download(
          JSON.stringify(data, null, 2) + "\n",
          "runefleet-activity.json",
          "application/json",
        );
        status.textContent = eventsText(total) + " exported";
      } catch (e) {
        if (!signal.aborted && e.name !== "AbortError") error.textContent = e.message;
      } finally {
        if (!signal.aborted) save.disabled = false;
      }
    }

    function show(path = "") {
      page = selected = null;
      search.value = "";
      period.value = "168";
      fit.setAttribute("aria-pressed", "true");
      for (const field of Object.values(fields)) field.replaceChildren();
      const endpoint = /^endpoint\/([a-z][a-z0-9]*(?:-[a-z0-9]+)*)$/.exec(path)?.[1];
      if (endpoint) fields.endpoint.add(new Option(endpoint, endpoint));
      load({ fresh: true });
    }
    function hide() {
      cancel();
      page = selected = null;
      content.replaceChildren();
      inspector.replaceChildren();
      stream.replaceChildren();
      chart.replaceChildren();
      summary.replaceChildren();
      indicator.replaceChildren();
      error.replaceChildren();
      note.textContent = "";
    }
    return {
      show,
      hide,
      destroy() {
        hide();
        small.removeEventListener("change", positionInspector);
        root.replaceChildren();
      },
    };
  }
  window.StudioActivity = Object.freeze({ create });
})();
