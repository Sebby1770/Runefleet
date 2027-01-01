/* Shared, text-only DOM constructors for the builder and analytics. */
(() => {
  "use strict";
  const paths = {
    activity: "M3 5h3m3 0h12M3 12h3m3 0h9M3 19h3m3 0h12",
    launch: "M12 2 3 6v5q0 7 9 11 9-4 9-11V6L12 2ZM8 12l3 3 5-6",
    rehearsal: "M3 5v14l9-7ZM13 5l9 7-9 7",
    experiment: "M4 5h16M4 19h16M8 5v6l-4 8m12-14v6l4 8M12 5v14M6 14h6m0-4h4",
    package: "m12 3 9 5v9l-9 5-9-5V8l9-5ZM3 8l9 5 9-5m-9 5v9M7.5 5.5l9 5V14",
    upload: "M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5",
    swap: "M3 7h17l-4-4M21 17H4l4 4",
    branch:
      "M5 3v13m3 2a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM18 8a3 3 0 1 1 0-6 3 3 0 0 1 0 6Zm0 0q0 8-10 10",

    calendar:
      "M7 3v4M17 3v4M3 10h18M5 5h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V7q0-2 2-2M7 14h2m3 0h2m-7 3h2m3 0h2",
    repeat: "M3 11V9a3 3 0 0 1 3-3h14l-3-3m3 3-3 3m4 4v2a3 3 0 0 1-3 3H4l3 3m-3-3 3-3",
    alert: "M12 3 2 20h20L12 3ZM12 10v4m0 3h.01",
    deploy:
      "M4 17l3-3 3 3-3 3-4 1zM10 15l-2-4C11 5 16 3 21 3c0 5-2 10-8 13l-3-1ZM9 10H3l4-4h5m2 9v6l4-4v-5M15 9h.1",
    pulse: "M2 12h5l3-8 4 16 3-8h5",
    clock: "M12 3a9 9 0 1 0 .1 0M12 7v5l3 2",
    pause: "M7 5h3v14H7zM14 5h3v14h-3z",
    arrow: "M3 12h17m-6-6 6 6-6 6",
    signal:
      "M9 7a6 6 0 0 0 0 10M15 7a6 6 0 0 1 0 10M6 4a10 10 0 0 0 0 16M18 4a10 10 0 0 1 0 16M12 10a2 2 0 1 0 .1 0",
    builder: "M3 3h7v7H3zM14 14h7v7h-7zM14 6h7m-3.5-3.5v7M6 14v4h4",
    insights: "M4 19V9m6 10V4m6 15v-6m5 6H2",
    flask: "M8 3h8m-6 0v7l-6 9q-1 2 2 2h12q3 0 2-2l-6-9V3M8 14h8",
    agent:
      "M5 6h14q2 0 2 2v10q0 2-2 2H5q-2 0-2-2V8q0-2 2-2ZM12 6V2M8 11v2m8-2v2m-6 3h4M1 11v4m22-4v4",
    stop: "M5 5h14v14H5Z",
    plus: "M12 5v14M5 12h14",
    minus: "M5 12h14",
    dotmenu: "M5 12h.1m6.9 0h.1m6.9 0h.1",
    folder: "M3 5h6l2 2h10v12H3zM3 10h18",
    pencil: "m4 16 12-12 4 4L8 20H4zm10-10 4 4",
    save: "M4 4h13l3 3v13H4zM8 4v6h8V4m-8 16v-6h8v6",
    undo: "M9 5 4 10l5 5M4 10h10a6 6 0 0 1 0 12",
    redo: "m15 5 5 5-5 5m5-5H10a6 6 0 0 0 0 12",
    fit: "M3 9V4h5m8 0h5v5m0 6v5h-5m-8 0H3v-5",
    arrange: "M3 9h6v6H3zM15 3h6v6h-6zM15 15h6v6h-6zM9 12h3M15 6h-3v12h3",
    settings:
      "M4 7h5m5 0h6M4 17h8m5 0h3M9 7a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0m3 10a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0",
    duplicate: "M9 9h11v11H9zM15 6V4H4v11h2",
    trash: "M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15m-8 4v7m4-7v7",
    code: "m7 7-5 5 5 5M17 7l5 5-5 5M14 4l-4 16",
    down: "m6 9 6 6 6-6",
    right: "m9 5 7 7-7 7",
    back: "M20 12H4m7 7-7-7 7-7",
    download: "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
    up: "M12 20V4m-6 6 6-6 6 6",
    close: "M6 6l12 12M6 18 18 6",
    check: "m4 12 5 5L20 6",
    history: "M4 5v5h5M4 10a8.5 8.5 0 1 1 1 7M12 7v6l3 2",
    link: "m10 13 4-4M9 8l3-3a5 5 0 1 1 7 7l-3 3M15 16l-3 3a5 5 0 0 1-7-7l3-3",
    run: "M6 4v16l14-8z",
    file: "M5 3h10l4 4v14H5zM14 3v5h5M9 12h6M9 16h4",
    compare: "M3 7h17l-4-4M21 17H4l4 4",
    refresh: "M20 5v5h-5M4 19v-5h5M20 10A8.4 8.4 0 0 0 5 7m-1 7a8.4 8.4 0 0 0 15 3",
    clean: "m5 4 3 7 7 3-7 3-3 6-2-6-2-3 2-3zm12-2 1.5 4L22 7.5 18.5 9 17 13l-1.5-4L12 7.5 15.5 6Z",
    brief: "M4 5h16M4 10h12M4 15h16M4 20h8",
    keywords: "M10 3 7 21M17 3l-3 18M4 9h17M3 15h17",
    checklist: "m3 6 2 2 4-4m3 2h9M3 13l2 2 4-4m3 2h9M3 20l2 2 4-4m3 2h9",
    stats: "M4 19v-8m5 8V4m6 15V8m5 11v-6",
    combine: "M12 2 2 7l10 5 10-5-10-5ZM2 12l10 5 10-5M2 17l10 5 10-5",
  };
  function el(tag, cls, ...children) {
    const element = document.createElement(tag);
    if (cls) element.className = cls;
    element.append(...children.filter((c) => c !== null && c !== undefined));
    return element;
  }
  const vector = (tag, attrs, ...children) => {
    const item = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, val] of Object.entries(attrs)) item.setAttribute(key, val);
    item.append(...children);
    return item;
  };
  const icon = (name) =>
    vector(
      "svg",
      { viewBox: "0 0 24 24", class: "icon", "aria-hidden": true },
      vector("path", { d: paths[name], "stroke-width": name === "dotmenu" ? 4 : 1.8 }),
    );
  function button(label, cb, style = "button secondary", symbol, compact = false) {
    const b = el("button", style, symbol ? icon(symbol) : null, compact ? null : label);
    if (compact) {
      b.setAttribute("aria-label", label);
      b.title = label;
    }
    b.type = "button";
    b.addEventListener("click", cb);
    return b;
  }
  function download(text, name, type) {
    const link = el("a");
    link.href = URL.createObjectURL(new Blob([text], { type }));
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 2000);
  }
  window.StudioUI = Object.freeze({ el, vector, button, icon, download });
})();
