import assert from "node:assert/strict";
import test from "node:test";

async function render(path = "/") {
  const workerUrl = new URL("../dist/server/index.js", import.meta.url);
  workerUrl.searchParams.set("test", `${process.pid}-${Date.now()}`);
  const { default: worker } = await import(workerUrl.href);

  return worker.fetch(
    new Request(`http://localhost${path}`, {
      headers: { accept: "text/html" },
    }),
    {
      ASSETS: {
        fetch: async () => new Response("Not found", { status: 404 }),
      },
    },
    {
      waitUntil() {},
      passThroughOnException() {},
    },
  );
}

test("server-renders the public station experience", async () => {
  const response = await render("/");
  assert.equal(response.status, 200);
  assert.match(response.headers.get("content-type") ?? "", /^text\/html\b/i);

  const html = await response.text();
  assert.match(html, /<title>Zoom Black Magic<\/title>/i);
  assert.match(html, /On Air\. All Night Long\./);
  assert.match(html, /Tune in now/i);
  assert.match(html, /Checking station/i);
  assert.match(html, /Owner login/i);
  assert.match(html, /Classic Jazz/);
  assert.match(html, /Smooth Soul/);
  assert.match(html, /Late Night R&amp;B/);
  assert.doesNotMatch(html, /codex-preview|react-loading-skeleton/i);
});

test("server-renders the private studio console shell", async () => {
  const response = await render("/admin");
  assert.equal(response.status, 200);
  assert.match(response.headers.get("content-type") ?? "", /^text\/html\b/i);

  const html = await response.text();
  assert.match(html, /Studio Console/);
  assert.match(html, /Your station/);
  assert.match(html, /Live loop/);
  assert.match(html, /Add music/);
  assert.match(html, /Drop a batch of MP3s here/);
  assert.match(html, /Add to loop/);
  assert.match(html, /Play now/);
  assert.match(html, /Hear live music/);
  assert.match(html, /Hold to talk/);
  assert.match(html, /Releasing it stops microphone capture/i);
  assert.match(html, /Headphones strongly recommended/i);
  assert.match(html, /Your microphone is never played back to you/i);
  assert.doesNotMatch(
    html,
    /Journey|Priority queue|Play Next|Needs review|>Mood<|>Energy</i,
  );
});
