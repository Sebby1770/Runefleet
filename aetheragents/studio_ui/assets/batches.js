/* The server admits the full dataset atomically. Polling only follows existing runs. */
(() => {
  "use strict";
  const { el, button, icon, download } = window.StudioUI;
  const example = [
    "Maya will book the launch demo. Theo will share the agenda.",
    "Review the pilot feedback by Tuesday. Send the pilot report to Lina.",
    "Update pricing on the website. Verify the new pricing at checkout.",
    "Publish the release notes. Schedule the team retrospective.",
  ].join("\n");
  const formats = {
    lines: "One prompt per line. Empty lines are skipped.",
    csv: "Use a prompt column with a header. Other columns stay in the browser.",
    json: 'Use a JSON array of strings or objects with a "prompt" field.',
  };
  const uid = () =>
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
      b.toString(16).padStart(2, "0"),
    ).join("");
  const qty = (n, unit) => n + " " + unit + (n === 1 ? "" : "s");
  const stamp = (seconds) =>
    new Date(seconds * 1000).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    });
  const active = (b) => b.running + b.queued;
  const label = (flow) => flow.name + (flow.version ? " · v" + flow.version : " · Starter");
  const status = (b) =>
    active(b)
      ? "running"
      : b.failed
        ? "failed"
        : b.cancelled
          ? "cancelled"
          : b.expired
            ? "expired"
            : "completed";
  const tag = (value) => el("span", "bt-tag bt-" + value, value[0].toUpperCase() + value.slice(1));
  const field = (name, input) => el("label", "bd-field", el("span", "", name), input);
  const actions = (...children) => el("div", "bt-actions", ...children);

  // Parse CSV locally, including escaped quotes, commas and quoted line breaks.
  function csvPrompts(text) {
    const rows = [];
    const cells = [];
    const field = /(?:"((?:[^"]|"")*)"|([^",\r\n]*))(,|\r\n|\r|\n|$)/y;
    while (field.lastIndex < text.length) {
      const m = field.exec(text);
      if (!m) throw Error("Check the quotes and commas in your CSV.");
      cells.push(m[1] === undefined ? m[2] : m[1].replaceAll('""', '"'));
      if (m[3] === ",") {
        if (field.lastIndex < text.length) continue;
        cells.push("");
      }
      if (cells.length > 1 || cells[0].trim()) rows.push(cells.slice());
      cells.length = 0;
    }
    const header = (rows.shift() || []).map((c) => c.trim().toLowerCase());
    if (header.filter((h) => h === "prompt").length !== 1)
      throw Error("Include exactly one column named prompt.");
    const col = header.indexOf("prompt");
    return rows.map((row, i) => {
      if (row.length !== header.length)
        throw Error("Check the number of columns in data row " + (i + 1) + ".");
      return row[col];
    });
  }
  function parse(text, format, limit) {
    if (!text.trim()) throw Error("Add at least one prompt.");
    let prompts;
    if (format === "csv") prompts = csvPrompts(text);
    else if (format === "json") {
      let data;
      try {
        data = JSON.parse(text);
      } catch {
        throw Error("Check the JSON syntax.");
      }
      if (!Array.isArray(data)) throw Error("Use a JSON array.");
      prompts = data.map((v) => (typeof v === "string" ? v : v?.prompt));
    } else prompts = text.split(/\r?\n|\r/).filter((s) => s.trim());
    if (!prompts.length || prompts.length > limit)
      throw Error("Use between 1 and " + limit + " prompts.");
    const bad = prompts.findIndex(
      (p) => typeof p !== "string" || !p.trim() || Array.from(p).length > 4000,
    );
    if (bad >= 0) throw Error("Row " + (bad + 1) + " needs text between 1 and 4,000 characters.");
    return prompts;
  }
  function exportCsv(batch) {
    // Spreadsheets interpret formula prefixes even when a cell is quoted.
    function cell(value) {
      let text = String(value ?? "");
      if (/^\s*[=+@\-＝＋＠－]|^[\t\r\n]/.test(text)) text = "'" + text;
      return '"' + text.replaceAll('"', '""') + '"';
    }
    const sheet = [
      [
        "row",
        "status",
        "prompt",
        ...batch.output_ids.map((k) => "output." + k),
        "error",
        "run_id",
        "workflow_id",
        "duration_s",
        "tokens",
        "cost_usd",
      ],
      ...batch.rows.map((r, i) => [
        i + 1,
        r.status,
        r.prompt,
        ...batch.output_ids.map((k) => r.outputs?.[k]),
        r.error,
        r.run_id,
        batch.workflow_id,
        r.duration,
        r.tokens,
        r.cost_usd,
      ]),
    ];
    download(
      sheet.map((line) => line.map(cell).join(",")).join("\r\n") + "\r\n",
      "batch-" + batch.id + ".csv",
      "text/csv;charset=utf-8",
    );
  }

  function create(host) {
    const root = document.querySelector('[data-panel="batches"]');
    const dialog = el("dialog", "bd-dialog bt-dialog");
    document.body.append(dialog);
    const errors = el("div", "bd-alert");
    errors.setAttribute("role", "alert");
    errors.hidden = true;
    const body = el("div", "bt-body");
    const live = el("span", "sr-only");
    live.setAttribute("role", "status");
    root.replaceChildren(errors, live, body);
    let generation = 0,
      timer,
      busy = false,
      disposed = false,
      pending = null;
    const writable = host.canOperate();
    const post = (path, data) =>
      host.api(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      });
    function fail(err) {
      if (err.name === "AbortError" || disposed) return;
      errors.replaceChildren(err.message || "Unable to load this batch.");
      errors.hidden = false;
      errors.scrollIntoView({ block: "nearest" });
    }
    function modal(title, ...children) {
      const heading = el("h2", "", title);
      heading.id = "bt-title";
      dialog.setAttribute("aria-labelledby", heading.id);
      dialog.replaceChildren(
        el(
          "header",
          "detail-head",
          heading,
          button("Close", () => dialog.close(), "icon-button", "close", true),
        ),
        ...children,
      );
      dialog.showModal();
      dialog.scrollTop = 0;
    }
    function go(path = "") {
      host.selectView(path ? "batches/" + path : "batches");
    }
    const header = (title, sub, ...controls) =>
      el(
        "div",
        "bt-header",
        el("div", "", el("h1", "", title), el("p", "", sub)),
        actions(...controls),
      );
    function recent(batches) {
      const panel = el(
        "section",
        "bt-card bt-history",
        el(
          "div",
          "bt-between",
          el("h2", "", "Recent batches"),
          button(
            "Refresh batches",
            async (event) => {
              const refresh = event.currentTarget;
              refresh.disabled = true;
              errors.hidden = true;
              try {
                const latest = await host.api("batches");
                if (!panel.isConnected) return;
                const updated = recent(latest.batches);
                panel.replaceWith(updated);
                updated.querySelector("button").focus({ preventScroll: true });
              } catch (err) {
                if (panel.isConnected) fail(err);
              } finally {
                refresh.disabled = false;
              }
            },
            "icon-button",
            "refresh",
            true,
          ),
        ),
      );
      if (!batches.length)
        panel.append(el("p", "bt-empty", "Completed batches and live progress will appear here."));
      for (const b of batches) {
        const link = button("", () => go(b.id), "bt-record");
        link.append(
          el(
            "span",
            "bt-name",
            el("strong", "", b.name),
            el("small", "", b.workflow_name + " · v" + b.version + " • " + stamp(b.created)),
          ),
          el("span", "bt-count", b.completed + " / " + b.total + " complete"),
          tag(status(b)),
          icon("right"),
        );
        panel.append(link);
      }
      return panel;
    }
    function review(flow, name, prompts, epoch) {
      const external = flow.nodes.filter((n) => n.operation === "agent");
      const sample = el("ol", "bt-prompts", ...prompts.map((p) => el("li", "", p)));
      const error = el("div", "bd-error");
      error.setAttribute("role", "alert");
      const submit = button(
        (flow.id ? "Start " : "Save & start ") + qty(prompts.length, "run"),
        async () => {
          if (busy || epoch !== generation) return;
          busy = true;
          submit.disabled = true;
          error.textContent = "";
          const signature = JSON.stringify([flow.id || flow.name, name, prompts]);
          if (pending?.signature !== signature) pending = { signature, saveKey: uid(), key: uid() };
          const attempt = pending;
          try {
            let entry = flow;
            if (!flow.id) {
              entry = await post("blueprints", { request_key: attempt.saveKey, definition: flow });
              if (disposed) return;
              host.published(entry);
            }
            const b = await post("batches", {
              request_key: attempt.key,
              name,
              prompts,
              workflow_id: entry.id,
            });
            pending = null;
            if (epoch === generation) {
              dialog.close();
              go(b.id);
            }
          } catch (e) {
            if (epoch !== generation || e.name === "AbortError") return;
            error.textContent = e.message + " Retry here to reuse the same request.";
            submit.textContent = "Retry batch";
            error.scrollIntoView({ block: "nearest" });
          } finally {
            busy = false;
            submit.disabled = false;
          }
        },
        "button primary",
        "run",
      );
      modal(
        "Review batch",
        el("h3", "", name),
        el(
          "p",
          "",
          label(flow) +
            " • " +
            qty(prompts.length, "prompt") +
            " • " +
            qty(flow.nodes.length, "agent") +
            " per run",
        ),
        sample,
        external.length
          ? el(
              "p",
              "bt-warning",
              qty(external.length, "server agent") +
                " per run. These agents may call external services or incur charges. Run limits apply separately to each row.",
            )
          : el("p", "bt-local", "Local operations only. No provider calls."),
        el(
          "p",
          "",
          (flow.id ? "" : "Studio will save this starter as version 1. ") +
            "Runs continue on the server if you close this tab. Inputs and results are visible to the workspace.",
        ),
        error,
        el(
          "div",
          "dialog-actions",
          button("Go back", () => dialog.close()),
          submit,
        ),
      );
    }
    async function compose(payload, pinned, epoch, previous = null) {
      const head = header(
        "Batches",
        writable
          ? "Run a saved workflow across a dataset and export every result."
          : "Explore results from this workspace. Operators can start new batches.",
      );
      const history = recent(payload.batches);
      if (!writable) {
        body.replaceChildren(head, history);
        return;
      }
      const library = host.library();
      const starter = /^starter-(\d+)$/.exec(pinned);
      if (pinned && !starter && !library.some((f) => f.id === pinned)) {
        const match = /^bp-([a-f0-9]{32})-v[1-9]\d*$/.exec(pinned);
        if (!match) throw Error("Invalid workflow version.");
        const { versions } = await host.api("blueprints/" + match[1]);
        const selected = versions.find((f) => f.id === pinned);
        if (!selected) throw Error("Workflow version unavailable.");
        library.unshift(selected);
      }
      if (epoch !== generation) return;
      const available = [...library, ...window.StudioBuilder.templates];
      const initial = starter
        ? library.length + Number(starter[1])
        : available.findIndex((f) => f.id === pinned);
      if (initial >= available.length) throw Error("Starter unavailable.");
      const workflow = el("select", "bd-input");
      const labels = new Map();
      for (const f of available) labels.set(label(f), (labels.get(label(f)) || 0) + 1);
      available.forEach((f, i) => {
        const suffix = f.id && labels.get(label(f)) > 1 ? " · " + f.blueprint_id.slice(0, 6) : "";
        workflow.add(new Option(label(f) + suffix, String(i)));
      });
      workflow.selectedIndex = Math.max(0, initial);
      const current = () => available[workflow.selectedIndex];
      const pin = el("div", "bt-pin");
      const name = el("input", "bd-input");
      name.maxLength = 80;
      name.value = "Launch notes";
      const format = el("select", "bd-input");
      for (const [key, label] of [
        ["lines", "Lines"],
        ["csv", "CSV"],
        ["json", "JSON"],
      ])
        format.add(new Option(label, key));
      format.setAttribute("aria-label", "Input format");
      const input = el("textarea", "bd-input");
      input.setAttribute("aria-label", "Dataset");
      input.spellcheck = false;
      input.maxLength = 1048576;
      input.rows = 7;
      input.placeholder = "Paste prompts or import a file…";
      input.value = example;
      if (previous) {
        if (previous.expired)
          throw Error("This dataset contains removed inputs. Start a new batch instead.");
        name.value = Array.from(previous.name + " copy")
          .slice(0, 80)
          .join("");
        input.value = JSON.stringify(
          previous.rows.map((r) => r.prompt),
          null,
          2,
        );
        format.value = "json";
      }
      const hint = el("small", "");
      const events = el("span", "bt-total");
      events.setAttribute("role", "status");
      const picker = el("input", "");
      picker.type = "file";
      picker.accept = ".txt,.csv,.json";
      picker.hidden = true;
      const preview = button(
        "Review batch",
        () => {
          try {
            review(
              current(),
              name.value.trim(),
              parse(input.value, format.value, payload.limit),
              epoch,
            );
          } catch (e) {
            fail(e);
          }
        },
        "button primary",
        "right",
      );
      const alert = el("div", "bd-error");
      alert.setAttribute("role", "alert");
      function update() {
        const f = current();
        const external = f.nodes.filter((n) => n.operation === "agent").length;
        pin.replaceChildren(
          el(
            "strong",
            "",
            icon("arrange"),
            qty(f.nodes.length, "agent") +
              " · " +
              (external ? qty(external, "server agent") : "Local only"),
          ),
          el(
            "small",
            "",
            f.id
              ? "Every row uses version " + f.version + " of this workflow."
              : "Save this starter when you confirm the batch.",
          ),
        );
        hint.textContent = formats[format.value];
        try {
          const count = parse(input.value, format.value, payload.limit).length;
          if (!name.value.trim()) throw Error("Give your batch a name.");
          events.textContent = qty(count, "row") + " / " + payload.limit;
          alert.textContent = "";
          preview.disabled = false;
        } catch (e) {
          events.textContent = "";
          alert.textContent = e.message;
          preview.disabled = true;
        }
      }
      picker.onchange = async () => {
        const file = picker.files[0];
        picker.value = "";
        if (!file) return;
        preview.disabled = true;
        try {
          if (file.size > 1024 * 1024) throw Error("Use a file smaller than 1 MiB.");
          const text = await file.text();
          if (epoch !== generation) return;
          format.value = /\.json$/i.test(file.name)
            ? "json"
            : /\.csv$/i.test(file.name)
              ? "csv"
              : "lines";
          input.value = text;
          if (name.value === "Launch notes") name.value = "Imported dataset";
          update();
        } catch (e) {
          update();
          alert.textContent = e.message;
        }
      };
      const loadExample = () => {
        name.value = "Launch notes";
        input.value = example;
        format.value = "lines";
        update();
      };
      const setup = el(
        "div",
        "bt-setup",
        el("h2", "", icon("combine"), "New batch"),
        field("Batch name", name),
        field("Workflow version", workflow),
        pin,
        button("Open builder", () => host.selectView("builder"), "bt-link", "builder"),
      );
      const data = el(
        "div",
        "bt-data",
        el(
          "div",
          "bt-between",
          el("h2", "", "Dataset"),
          actions(
            button("Use example", loadExample, "bt-link"),
            button("Import file", () => picker.click(), "small-button", "up"),
            picker,
            format,
          ),
        ),
        hint,
        input,
        alert,
        el("div", "bt-between", events, preview),
      );
      workflow.onchange = format.onchange = input.oninput = name.oninput = update;
      update();
      body.replaceChildren(head, el("section", "bt-card bt-compose", setup, data), history);
    }

    function confirmCancel(b, epoch) {
      const error = el("div", "bd-error");
      error.setAttribute("role", "alert");
      const stop = button(
        "Cancel runs",
        async () => {
          stop.disabled = true;
          try {
            await post("batches/" + b.id + "/cancel", {});
            if (epoch === generation) {
              dialog.close();
              go(b.id);
            }
          } catch (err) {
            error.textContent = err.message;
            stop.disabled = false;
          }
        },
        "button primary",
        "stop",
      );
      modal(
        "Cancel remaining runs?",
        el(
          "p",
          "",
          "Queued and running rows will be cancelled. Completed results stay available. External work already sent may still finish.",
        ),
        error,
        el(
          "div",
          "dialog-actions",
          button("Keep running", () => dialog.close()),
          stop,
        ),
      );
    }
    function results(batch, epoch) {
      const name = label({ name: batch.workflow_name, version: batch.version });
      const head = header(
        batch.name,
        name + " • " + batch.author + " • " + stamp(batch.created),
        writable
          ? button("New batch", () => go("new/" + batch.workflow_id), "button secondary", "plus")
          : null,
      );
      const back = button("All batches", () => go(), "bt-link", "back");
      const banner = el("section", "bt-banner");
      const list = el("section", "bt-card bt-results");
      const resultsTitle = el("h2", "", "Results");
      const filter = el("select", "bd-input");
      filter.setAttribute("aria-label", "Filter by status");
      for (const mode of [
        "All rows",
        "Completed",
        "Failed",
        "Running",
        "Queued",
        "Cancelled",
        "Expired",
      ])
        filter.add(new Option(mode, mode === "All rows" ? "" : mode.toLowerCase()));
      const saveJson = button(
        "JSON",
        () =>
          download(
            JSON.stringify(batch, null, 2) + "\n",
            "batch-" + batch.id + ".json",
            "application/json",
          ),
        "small-button",
        "download",
      );
      const saveCsv = button("CSV", () => exportCsv(batch), "small-button", "download");
      saveCsv.title = "Download results as CSV";
      saveJson.title = "Download results as JSON";
      const grid = el("div", "bt-grid");
      list.append(el("div", "bt-between", resultsTitle, actions(filter, saveCsv, saveJson)), grid);
      body.replaceChildren(back, head, banner, list);
      const rows = [];
      function drawRows() {
        let shown = 0;
        for (const [i, row] of batch.rows.entries()) {
          let item = rows[i];
          if (!item || item.dataset.state !== row.status) {
            const summary = el(
              "summary",
              "",
              el("span", "bt-idx", String(i + 1).padStart(2, "0")),
              el("span", "bt-prompt", row.prompt || "Run removed or expired"),
              tag(row.status),
              icon("down"),
            );
            const content = el("div", "bt-preview");
            const details = el("details", "bt-item", summary, content);
            details.open = item?.open ?? (i === 0 && row.status !== "expired");
            details.dataset.state = row.status;
            if (row.run_id) {
              content.append(
                el(
                  "div",
                  "bt-between",
                  el("h3", "", "Input"),
                  button(
                    "Open run",
                    async () => {
                      try {
                        await host.inspect(row.run_id);
                      } catch (err) {
                        if (epoch === generation) fail(err);
                      }
                    },
                    "bt-link",
                    "history",
                  ),
                ),
                el("pre", "", row.prompt),
              );
              for (const [key, text] of Object.entries(row.outputs)) {
                content.append(
                  el("h3", "", "Output · " + key),
                  el("pre", "bt-output", text ?? "No text output"),
                );
              }
              if (row.error) content.append(el("p", "bd-error", row.error));
              if (row.status === "completed") {
                const metrics = [row.duration.toFixed(2) + " s", qty(row.tokens, "reported token")];
                if (row.cost_usd != null)
                  metrics.push("$" + row.cost_usd.toFixed(4) + " estimated");
                content.append(el("p", "bt-wait", metrics.join(" · ")));
              }
              if (["queued", "running"].includes(row.status))
                content.append(el("p", "bt-wait", "Waiting for output…"));
            } else content.append(el("p", "bt-wait", "This row no longer has a saved run."));
            if (item) item.replaceWith(details);
            else grid.append(details);
            rows[i] = details;
            item = details;
          }
          item.hidden = Boolean(filter.value && row.status !== filter.value);
          if (!item.hidden) shown++;
        }
        grid.querySelector(".bt-empty")?.remove();
        if (!shown) grid.append(el("p", "bt-empty", "No rows match this filter."));
      }
      filter.onchange = drawRows;
      function render() {
        const inFlight = active(batch);
        const n = batch.total;
        const title = inFlight
          ? "Running batch"
          : batch.completed === n
            ? "Batch complete"
            : "Batch finished";
        const counts = [
          qty(n, "row"),
          ...["running", "queued", "failed", "cancelled", "expired"]
            .filter((k) => batch[k])
            .map((k) => batch[k] + " " + k),
        ];
        const progress = el(
          "div",
          "bt-progress",
          ...batch.rows.map((row) => el("i", "bt-" + row.status)),
        );
        progress.setAttribute("aria-hidden", "true");
        banner.replaceChildren(
          el(
            "div",
            "bt-between",
            el("div", "", el("h2", "", title), el("p", "", counts.join("  ·  "))),
            el(
              "div",
              "bt-score",
              el("strong", "", batch.completed + " / " + n),
              el("small", "", "completed"),
            ),
          ),
          progress,
        );
        const message = title + ". " + batch.completed + " of " + n + " completed.";
        if (live.textContent !== message) live.textContent = message;
        resultsTitle.textContent = inFlight ? "Live results" : "Results";
        saveCsv.disabled = saveJson.disabled = !!inFlight;
        const stop = head.querySelector(".bt-cancel");
        if (inFlight && writable && !stop)
          head.lastElementChild.prepend(
            button(
              "Cancel batch",
              () => confirmCancel(batch, epoch),
              "button secondary bt-cancel",
              "stop",
            ),
          );
        if (!inFlight) {
          stop?.remove();
          if (writable && !batch.expired && !head.querySelector(".bt-copy"))
            head.lastElementChild.append(
              button(
                "Reuse inputs",
                () => go("reuse/" + batch.id),
                "button primary bt-copy",
                "duplicate",
              ),
            );
        }
        drawRows();
      }
      async function follow() {
        try {
          const latest = await host.api("batches/" + batch.id);
          if (epoch !== generation) return;
          batch = latest;
          render();
          if (active(batch)) timer = setTimeout(follow, 1100);
          else host.refreshRuns();
        } catch (e) {
          if (epoch === generation) {
            fail(e);
            errors.append(button("Reconnect", () => go(batch.id), "small-button", "refresh"));
          }
        }
      }
      render();
      if (active(batch)) timer = setTimeout(follow, 650);
      else host.refreshRuns();
    }
    function hide() {
      generation++;
      dialog.close();
      clearTimeout(timer);
    }
    async function show(path = "") {
      hide();
      const epoch = generation;
      body.replaceChildren(el("p", "bt-empty", "Loading batches…"));
      errors.hidden = true;
      try {
        if (writable && /^reuse\/[a-f0-9]{32}$/.test(path)) {
          const [data, previous] = await Promise.all([
            host.api("batches"),
            host.api("batches/" + path.slice(6)),
          ]);
          if (epoch === generation) await compose(data, previous.workflow_id, epoch, previous);
        } else if (!path || path === "new" || path.startsWith("new/")) {
          const data = await host.api("batches");
          if (epoch === generation) await compose(data, path.slice(4), epoch);
        } else {
          if (!/^[a-f0-9]{32}$/.test(path)) throw Error("Invalid batch link.");
          const b = await host.api("batches/" + path);
          if (epoch === generation) results(b, epoch);
        }
      } catch (e) {
        if (epoch === generation) {
          fail(e);
          body.replaceChildren(button("All batches", () => go(), "button secondary", "back"));
        }
      }
    }
    return {
      show,
      hide,
      destroy() {
        hide();
        disposed = true;
        pending = null;
        dialog.remove();
        root.replaceChildren();
      },
    };
  }
  window.StudioBatches = Object.freeze({ create });
})();
