const test = require("node:test");
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function loadRenderedBrowserPage() {
  const root = path.resolve(__dirname, "..");
  const python = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
  return execFileSync(
    python,
    ["-c", "from vibesorter.browser.ui import render_page; print(render_page())"],
    {
      cwd: root,
      encoding: "utf8",
      env: { ...process.env, PYTHONPATH: [path.join(root, "src"), process.env.PYTHONPATH].filter(Boolean).join(path.delimiter) },
    },
  );
}

function createHarness() {
  const elements = new Map();
  const calls = [];
  const listeners = {};
  let document;

  class Element {
    constructor(id) {
      this.id = id;
      this.hidden = ["modal", "empty", "more", "preferences-panel"].includes(id);
      this.disabled = false;
      this.value = id === "sort" ? "path" : id === "corrected-label" ? "Dark / Moody" : "";
      this.textContent = "";
      this.innerHTML = "";
      this.dataset = {};
      this.inserted = [];
      this.handlers = {};
      this.classList = {
        values: new Set(),
        add(name) { this.values.add(name); },
        remove(name) { this.values.delete(name); },
        toggle(name, force) {
          const enabled = force === undefined ? !this.values.has(name) : Boolean(force);
          if (enabled) this.values.add(name);
          else this.values.delete(name);
          return enabled;
        },
        contains(name) { return this.values.has(name); },
      };
    }
    addEventListener(name, callback) { this.handlers[name] = callback; }
    insertAdjacentHTML(_position, html) { this.inserted.push(html); }
    querySelectorAll(selector) { return this.id === "modal" && selector.startsWith("button") ? [get("close"), get("corrected-label")] : []; }
    querySelector(selector) {
      if (this.id === "modal" && selector === ".dialog") return get("dialog");
      return null;
    }
    focus() { document.activeElement = this; }
  }

  function get(id) {
    if (!elements.has(id)) elements.set(id, new Element(id));
    return elements.get(id);
  }

  document = {
    activeElement: null,
    getElementById: get,
    querySelectorAll() { return []; },
    querySelector() { return null; },
    addEventListener(name, callback) { listeners[name] = callback; },
  };

  const detailData = {
    path: "/fixture/photo.png",
    vibe: "Dark / Moody",
    top_ranked: "Dark / Moody",
    confidence: 0.86,
    confidence_category: "high confidence",
    reason: "Strong low-light and contrast signals.",
    margin: 0.21,
    profile: { colors: [], vibes: [] },
    scores: [{ name: "Dark / Moody", score: 0.86 }],
    file: { exists: true },
    correction: null,
  };

  async function fetchMock(url, options = {}) {
    calls.push({ url: String(url), method: options.method || "GET", body: options.body });
    let payload = {};
    if ((options.method || "GET") === "POST") {
      payload = url.endsWith("/api/corrections") ? { ok: true, local_only: true }
        : url.endsWith("/undo") ? { undone: true }
          : { cleared: 1 };
    } else if (String(url).startsWith("/api/status")) {
      payload = { state: "ready", count: 1, message: "1 indexed image available." };
    } else if (String(url).startsWith("/api/attributes")) {
      payload = { values: { media_type: [], colors: [], temperature: [], saturation: [], brightness: [], vibes: [] } };
    } else if (String(url).startsWith("/api/images")) {
      payload = {
        total: 1,
        items: [{ path: detailData.path, vibe: detailData.vibe, confidence: 0.86, confidence_category: "high confidence", profile: {} }],
      };
    } else if (String(url).startsWith("/api/image-details")) {
      payload = detailData;
    } else if (String(url).startsWith("/api/preferences")) {
      payload = { adjustments: {}, corrections: [] };
    }
    return {
      ok: true,
      status: 200,
      headers: { get: () => "application/json; charset=utf-8" },
      async json() { return payload; },
      async text() { return JSON.stringify(payload); },
    };
  }

  const globals = [
    "filters", "query", "sort", "grid", "summary", "empty", "more",
    "active", "modal", "detail", "db-status",
  ];
  const context = {
    document,
    window: {},
    fetch: fetchMock,
    URLSearchParams,
    console: { debug() {}, warn() {}, error() {} },
    confirm: () => true,
    setImmediate,
  };
  for (const id of globals) context[id] = get(id);
  const html = loadRenderedBrowserPage();
  const script = html.match(/<script>\s*([\s\S]*?)<\/script>/)?.[1];
  assert.ok(script, "rendered browser page must contain its application script");
  vm.runInNewContext(script, context, { filename: "vibesorter-browser-ui.js" });
  return { context, calls, listeners, document, get, detailData, html };
}

test("browser page executes its real script and defines the JSON request helper", async () => {
  const harness = createHarness();
  assert.equal(typeof harness.context.fetchJson, "function", "undefined fetchJson must fail this regression test");
  await harness.context.load();
  await new Promise((resolve) => setImmediate(resolve));
  assert.ok(harness.get("grid").inserted.some((item) => item.includes("/fixture/photo.png")));
  assert.ok(harness.calls.some((call) => call.url.startsWith("/api/images")));
  assert.equal(harness.get("summary").textContent, "Showing 1 of 1 images");
});

test("browser search, details, correction saving and preferences execute end to end", async () => {
  const harness = createHarness();
  harness.get("query").value = "portrait";
  await harness.context.load();
  assert.ok(harness.calls.some((call) => call.url.includes("q=portrait")), "search query must reach the images endpoint");

  const card = { focus() { harness.document.activeElement = this; } };
  harness.document.activeElement = card;
  await harness.context.openDetail("/fixture/photo.png");
  assert.equal(harness.get("modal").hidden, false);
  assert.ok(harness.html.includes("aria-labelledby"));
  assert.ok(harness.get("detail").innerHTML.includes("Mark correct"));

  await harness.context.saveCorrection(harness.detailData, "correct");
  const saved = harness.calls.find((call) => call.url === "/api/corrections");
  assert.ok(saved, "saving a correction must issue the local correction request");
  assert.equal(JSON.parse(saved.body).verdict, "correct");

  await harness.context.showPreferences();
  assert.ok(harness.calls.some((call) => call.url === "/api/preferences"));

  const keydown = harness.listeners.keydown;
  assert.equal(typeof keydown, "function");
  harness.get("close").focus();
  let prevented = false;
  keydown({ key: "Tab", shiftKey: true, preventDefault() { prevented = true; } });
  assert.equal(prevented, true, "Shift+Tab at the first control must wrap focus to the last control");
  assert.equal(harness.document.activeElement, harness.get("corrected-label"));
  keydown({ key: "Escape", preventDefault() {} });
  assert.equal(harness.get("modal").hidden, true);
  assert.equal(harness.document.activeElement, card, "closing the dialog restores focus to the invoking card");
});
