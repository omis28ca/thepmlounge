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

test("server-renders the studio sign-in form when signed out", async () => {
  const response = await render("/admin");
  assert.equal(response.status, 200);
  assert.match(response.headers.get("content-type") ?? "", /^text\/html\b/i);

  const html = await response.text();
  assert.match(html, /Studio sign-in/);
  assert.match(html, /Username/);
  assert.match(html, /Password/);
  assert.doesNotMatch(
    html,
    /Live loop|Add to loop|Play now|Hold to talk|Journey|Priority queue|Play Next|Needs review/i,
  );
});
