// One-shot CDP driver for the wasm scene gate (RUST-12).
//
// Launched by tools/web_scene_gate.py with: <devtools-http-origin>
// <page-url> <timeout-seconds>. Creates the gate page as a fresh tab via
// the DevTools HTTP endpoint (`/json/new?url` — the tab navigates at
// creation, so no Page.navigate dance; the URL rides the query string
// raw because the endpoint does not percent-decode it), connects to the tab's DevTools
// WebSocket (Node >= 21 native WebSocket — no npm dependency), awaits
// the page's `globalThis.__luvatrixGateOutcome` promise, prints the
// resolved JSON on stdout, exits 0; prints `{"status":"error",...}` and
// exits nonzero on any failure (fail closed — the gate never passes on
// a driver problem).
const [origin, pageUrl, timeoutSeconds] = process.argv.slice(2);
const timeoutMs = Math.max(1, Number(timeoutSeconds)) * 1000;

const fail = (message) => {
  process.stdout.write(JSON.stringify({ status: "error", message: String(message) }));
  process.exit(1);
};

if (!origin || !pageUrl) {
  fail("usage: driver.mjs <devtools-http-origin> <page-url> <timeout-seconds>");
}

const deadline = Date.now() + timeoutMs;
const hardTimer = setTimeout(() => fail(`gate timed out after ${timeoutSeconds}s`), timeoutMs);

async function createTab() {
  for (let attempt = 0; attempt < 20; attempt++) {
    try {
      const response = await fetch(`${origin}/json/new?${pageUrl}`, {
        method: "PUT",
      });
      const created = await response.json();
      if (created && created.webSocketDebuggerUrl) {
        return created;
      }
    } catch {
      // the DevTools HTTP endpoint may still be warming up — retry
    }
    if (Date.now() > deadline) {
      fail(`timed out creating the gate tab at ${pageUrl}`);
    }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  fail(`could not create the gate tab at ${pageUrl}`);
}

const tab = await createTab();
const ws = new WebSocket(tab.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(new Error("websocket connect timeout")), 10000);
  ws.addEventListener("open", () => { clearTimeout(timer); resolve(); });
  ws.addEventListener("error", () => { clearTimeout(timer); reject(new Error("websocket error")); });
});

let nextId = 1;
const pending = new Map();
function send(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = nextId++;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
}
ws.addEventListener("message", (event) => {
  const message = JSON.parse(event.data);
  if (message.id && pending.has(message.id)) {
    const { resolve, reject } = pending.get(message.id);
    pending.delete(message.id);
    if (message.error) {
      reject(new Error(message.error.message));
    } else {
      resolve(message.result);
    }
  }
});

await send("Runtime.enable");
let outcome;
for (;;) {
  const evaluated = await send("Runtime.evaluate", {
    expression: "globalThis.__luvatrixGateOutcome",
    awaitPromise: true,
    returnByValue: true,
  });
  if (evaluated.exceptionDetails) {
    fail(evaluated.exceptionDetails.exception?.description || "page promise rejected");
  }
  if (evaluated.result && evaluated.result.value !== undefined) {
    outcome = evaluated.result.value;
    break;
  }
  // The tab is still loading (or the module script has not run yet) —
  // retry until the page sets its outcome promise (or the hard timer
  // fails the run).
  if (Date.now() > deadline) {
    fail("the gate page never set its outcome promise (module script failed to load?)");
  }
  await new Promise((resolve) => setTimeout(resolve, 250));
}
process.stdout.write(JSON.stringify(outcome), () => {
  // exit from the write callback: exiting immediately can truncate a
  // large piped write (the base64 frame payload is megabytes).
  clearTimeout(hardTimer);
  ws.close();
  process.exit(0);
});