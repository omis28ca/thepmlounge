import assert from "node:assert/strict";
import test from "node:test";

import { createServer } from "vite";

test("closing during WHIP signaling closes locally and deletes the late session once", async (t) => {
  const vite = await createServer({
    configFile: false,
    logLevel: "silent",
    server: { middlewareMode: true },
  });
  t.after(() => vite.close());
  const { WhipPublisher } = await vite.ssrLoadModule("/app/lib/whip-publisher.ts");

  const originalWindow = globalThis.window;
  const originalPeerConnection = globalThis.RTCPeerConnection;
  const originalFetch = globalThis.fetch;

  const peers = [];
  class FakePeerConnection {
    iceGatheringState = "complete";
    connectionState = "new";
    iceConnectionState = "new";
    localDescription = null;
    closed = false;

    constructor() {
      peers.push(this);
    }

    addTransceiver() {}
    addEventListener() {}
    removeEventListener() {}

    async createOffer() {
      return { type: "offer", sdp: "local offer" };
    }

    async setLocalDescription(description) {
      this.localDescription = description;
    }

    async setRemoteDescription() {
      throw new Error("a closed publisher must not apply the late answer");
    }

    close() {
      this.closed = true;
      this.connectionState = "closed";
      this.iceConnectionState = "closed";
    }
  }

  let resolveSignaling;
  const delayedSignaling = new Promise((resolve) => {
    resolveSignaling = resolve;
  });
  let signalRequestStarted;
  const signalingStarted = new Promise((resolve) => {
    signalRequestStarted = resolve;
  });
  const deleteRequests = [];

  globalThis.window = {
    RTCPeerConnection: FakePeerConnection,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  };
  globalThis.RTCPeerConnection = FakePeerConnection;
  globalThis.fetch = async (url, init = {}) => {
    if (init.method === "POST") {
      signalRequestStarted();
      return delayedSignaling;
    }
    if (init.method === "DELETE") {
      deleteRequests.push({ url, init });
      return new Response(null, { status: 204 });
    }
    throw new Error(`unexpected request: ${init.method ?? "GET"} ${url}`);
  };

  t.after(() => {
    if (originalWindow === undefined) delete globalThis.window;
    else globalThis.window = originalWindow;
    if (originalPeerConnection === undefined) delete globalThis.RTCPeerConnection;
    else globalThis.RTCPeerConnection = originalPeerConnection;
    globalThis.fetch = originalFetch;
  });

  const publisher = new WhipPublisher({
    url: "/studio-webrtc/studio-mic/whip",
    token: "publish-token",
    stream: { getAudioTracks: () => [{}] },
    turn: { urls: ["turn:example.test:3478"], username: "user", credential: "secret" },
    onDisconnected: () => {},
  });
  const connecting = publisher.connect();
  await signalingStarted;

  const firstClose = publisher.close();
  const secondClose = publisher.close();
  assert.equal(firstClose, secondClose, "close must return its one teardown operation");
  assert.equal(peers[0].closed, true, "the peer closes before signaling finishes");
  const connectionRejected = assert.rejects(connecting, /connection was closed/i);

  const signalingResponse = new Response("remote answer", {
    status: 201,
    headers: {
      Location: "https://media.example/studio-mic/whip/session-123",
    },
  });
  Object.defineProperty(signalingResponse, "url", {
    value: "https://admin.example/studio-webrtc/studio-mic/whip",
  });
  resolveSignaling(signalingResponse);
  await Promise.all([firstClose, secondClose, connectionRejected]);

  assert.equal(deleteRequests.length, 1);
  assert.equal(
    deleteRequests[0].url,
    "/studio-webrtc/studio-mic/whip/session-123",
  );
  assert.equal(deleteRequests[0].init.headers["If-Match"], "*");
  assert.equal(
    deleteRequests[0].init.headers["X-Studio-Publish-Token"],
    "publish-token",
  );
});
