/* The palette is ephemeral. Keep queries and results inside the current workspace. */
(() => {
  "use strict";
  const trigger = document.querySelector("#find-trigger");
  const dialog = document.querySelector("#find-dialog");
  const input = document.querySelector("#find-text");
  const list = document.querySelector("#find-options");
  const status = dialog.querySelector('[role="status"]');
  if (!/Mac|iPhone|iPad/.test(navigator.platform))
    trigger.querySelector("kbd").textContent = "Ctrl K";
  let source,
    session,
    items = [],
    matches = [],
    active = 0,
    info = "";
  function select(index) {
    list.children[active]?.setAttribute("aria-selected", "false");
    active = index;
    const selected = list.children[active];
    if (!selected) {
      input.removeAttribute("aria-activedescendant");
      return;
    }
    selected.setAttribute("aria-selected", "true");
    selected.scrollIntoView({ block: "nearest" });
    input.setAttribute("aria-activedescendant", selected.id);
  }
  function render(keepSelection = false) {
    const previous = keepSelection ? matches[active] : undefined;
    const terms = input.value.trim().toLowerCase().split(/\s+/);
    matches = items.filter(({ title, hint, kind, keywords }) => {
      const text = [title, hint, kind, keywords].join(" ").toLowerCase();
      return terms.every((word) => text.includes(word));
    });
    list.replaceChildren();
    matches.forEach(({ title, hint, kind }, i) => {
      const option = document.createElement("div");
      option.id = "find-match-" + i;
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", "false");
      const label = document.createElement("span");
      const strong = document.createElement("strong");
      strong.textContent = title;
      const sub = document.createElement("small");
      sub.textContent = hint;
      const category = document.createElement("span");
      category.textContent = kind;
      label.append(strong, sub);
      option.append(label, category);
      option.addEventListener("click", () => choose(i));
      list.append(option);
    });
    if (!matches.length) {
      const empty = document.createElement("p");
      empty.textContent = "No matches. Try a different name or commit.";
      list.append(empty);
    }
    status.textContent = info || (matches.length === 1 ? "1 result" : matches.length + " results");
    select(matches.length ? Math.max(0, matches.indexOf(previous)) : -1);
  }
  function choose(i) {
    const action = matches[i]?.open;
    if (!action) return;
    dialog.close();
    action();
  }
  function clear() {
    session?.abort();
    session = null;
    input.value = "";
    list.replaceChildren();
    matches = [];
    items = [];
    status.textContent = "";
    input.removeAttribute("aria-activedescendant");
  }
  async function open() {
    if (!source || document.querySelector("dialog[open]")) return;
    clear();
    const current = (session = new AbortController());
    items = source.entries();
    info = "Loading workspace…";
    dialog.showModal();
    input.focus();
    render();
    try {
      const [reviews, health, schedules, experiments, rehearsals] = await Promise.allSettled([
        window.ReviewDesk.reviews(current.signal),
        source.api("health", { signal: current.signal }),
        source.api("schedules", { signal: current.signal }),
        source.api("experiments", { signal: current.signal }),
        source.api("rehearsals", { signal: current.signal }),
      ]);
      if (current !== session || !dialog.open) return;
      for (const d of health.value?.endpoints || []) {
        items.push({
          kind: "Endpoint",
          title: d.name,
          hint:
            d.workflow_name +
            " · v" +
            d.workflow_version +
            " · " +
            (d.paused ? "paused" : d.health),
          keywords: "deployment " + d.workflow_id,
          open: () => source.selectView("deployments/" + d.name),
        });
        if (d.incident)
          items.push({
            kind: "Incident",
            title: d.name,
            hint: d.incident.status + " · " + d.incident.reasons.join(" · "),
            keywords: "monitoring health " + d.workflow_name,
            open: () => source.selectView("monitoring/" + d.name),
          });
        items.push(
          {
            kind: "Launch control",
            title: d.name,
            hint: "Promotion rules and reviews · " + d.workflow_name,
            keywords: "launch safeguards approval preflight",
            open: () => source.selectView("launches/" + d.name),
          },
          {
            kind: "Activity",
            title: d.name,
            hint: "Deployment and policy changes",
            keywords: "history audit timeline",
            open: () => source.selectView("activity/endpoint/" + d.name),
          },
        );
      }
      for (const s of schedules.value?.schedules || []) {
        items.push({
          kind: "Schedule",
          title: s.name,
          hint: s.endpoint + " · " + s.status,
          keywords: s.workflow_name,
          open: () => source.selectView("schedules/" + s.id),
        });
      }
      for (const job of rehearsals.value?.rehearsals || []) {
        items.push({
          kind: "Rehearsal",
          title: job.name,
          hint:
            job.endpoint +
            " · v" +
            job.candidate_version +
            " · " +
            (job.stale ? "Outdated" : job.verdict),
          keywords: [job.workflow_name, job.id, job.status, "traffic"].join(" "),
          open: () => source.selectView("rehearsals/" + job.id),
        });
      }
      for (const item of experiments.value?.experiments || []) {
        items.push({
          kind: "Experiment",
          title: item.name,
          hint:
            item.workflow_name +
            " · v" +
            item.baseline_version +
            " → v" +
            item.candidate_version +
            " · " +
            item.verdict,
          keywords: item.suite_name + " " + item.status + " " + item.id,
          open: () => source.selectView("experiments/" + item.id),
        });
      }
      for (const r of reviews.value || []) {
        items.push({
          kind: "Release",
          title: r.release + " · " + r.title,
          hint: [
            r.source,
            r.owner,
            r.sha.slice(0, 8),
            new Date(r.created * 1000).toLocaleString(),
          ].join(" · "),
          keywords: [
            r.sha,
            r.id,
            r.cohort,
            r.scenario,
            r.actor,
            r.verdict,
            r.decision?.verdict,
          ].join(" "),
          open: () => source.selectView("review/" + r.id + "/evidence"),
        });
      }
      info = [reviews, health, schedules, experiments, rehearsals].some(
        (r) => r.status === "rejected",
      )
        ? "Some results unavailable"
        : "";
    } catch (error) {
      if (current !== session || !dialog.open) return;
      info = "Releases unavailable";
    }
    render(true);
  }
  input.addEventListener("input", () => render());
  input.addEventListener("keydown", (evt) => {
    if (!matches.length || evt.isComposing) return;
    if (evt.key === "Enter") {
      evt.preventDefault();
      choose(active);
    }
    if (["ArrowDown", "ArrowUp"].includes(evt.key)) {
      evt.preventDefault();
      select((active + (evt.key === "ArrowDown" ? 1 : -1) + matches.length) % matches.length);
    }
  });
  document.addEventListener("keydown", (evt) => {
    if ((evt.metaKey || evt.ctrlKey) && evt.key.toLowerCase() === "k" && source && !evt.altKey) {
      if (document.querySelector("dialog[open]") && !dialog.open) return;
      evt.preventDefault();
      if (!evt.repeat) dialog.open ? dialog.close() : open();
    }
  });
  trigger.addEventListener("click", open);
  dialog.addEventListener("close", () => {
    if (!dialog.open) clear();
  });
  window.WorkspaceSearch = {
    connect(context) {
      source = context;
      trigger.disabled = false;
    },
    lock() {
      source = null;
      trigger.disabled = true;
      dialog.close();
      clear();
    },
  };
})();
