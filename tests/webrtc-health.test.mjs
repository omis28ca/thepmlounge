import assert from "node:assert/strict";
import test from "node:test";

import {
  monitorPeerHealth,
  rtpAudioBytes,
  waitForRtpFlow,
} from "../app/lib/webrtc-health.ts";

globalThis.window = globalThis;

class FakePeer extends EventTarget {
  connectionState = "connected";
  iceConnectionState = "connected";
  stats = [];
  statsCalls = 0;

  async getStats() {
    const index = Math.min(this.statsCalls, Math.max(this.stats.length - 1, 0));
    this.statsCalls += 1;
    return new Map((this.stats[index] ?? []).map((value, itemIndex) => [itemIndex, value]));
  }
}

const pause = (milliseconds) =>
  new Promise((resolve) => setTimeout(resolve, milliseconds));

test("counts only local audio RTP bytes in the requested direction", async () => {
  const peer = new FakePeer();
  peer.stats = [[
    { type: "inbound-rtp", kind: "audio", bytesReceived: 125 },
    { type: "inbound-rtp", kind: "video", bytesReceived: 900 },
    { type: "inbound-rtp", kind: "audio", bytesReceived: 500, isRemote: true },
    { type: "outbound-rtp", kind: "audio", bytesSent: 75 },
  ]];

  assert.equal(await rtpAudioBytes(peer, "inbound-rtp"), 125);
  assert.equal(await rtpAudioBytes(peer, "outbound-rtp"), 75);
});

test("does not report RTP ready until audio bytes are actually flowing", async () => {
  const peer = new FakePeer();
  peer.stats = [
    [{ type: "inbound-rtp", kind: "audio", bytesReceived: 0 }],
    [{ type: "inbound-rtp", kind: "audio", bytesReceived: 0 }],
    [{ type: "inbound-rtp", kind: "audio", bytesReceived: 256 }],
  ];

  await waitForRtpFlow(peer, "inbound-rtp", "no audio", 100, 1);
  assert.ok(peer.statsCalls >= 3);
});

test("allows a temporary disconnect to recover inside the grace period", async () => {
  const peer = new FakePeer();
  peer.stats = [[{ type: "outbound-rtp", kind: "audio", bytesSent: 64 }]];
  let failures = 0;
  const stop = monitorPeerHealth(
    peer,
    "outbound-rtp",
    () => {
      failures += 1;
    },
    { disconnectGraceMs: 25, pollMs: 100, stallMs: 1_000 },
  );

  peer.connectionState = "disconnected";
  peer.dispatchEvent(new Event("connectionstatechange"));
  await pause(5);
  peer.connectionState = "connected";
  peer.dispatchEvent(new Event("connectionstatechange"));
  await pause(35);
  stop();

  assert.equal(failures, 0);
});

test("reports a sustained disconnect once", async () => {
  const peer = new FakePeer();
  peer.stats = [[{ type: "inbound-rtp", kind: "audio", bytesReceived: 64 }]];
  let failures = 0;
  const stop = monitorPeerHealth(
    peer,
    "inbound-rtp",
    () => {
      failures += 1;
    },
    { disconnectGraceMs: 10, pollMs: 100, stallMs: 1_000 },
  );

  peer.connectionState = "disconnected";
  peer.dispatchEvent(new Event("connectionstatechange"));
  await pause(30);
  peer.dispatchEvent(new Event("connectionstatechange"));
  await pause(15);
  stop();

  assert.equal(failures, 1);
});

test("reports a connected RTP stream that stops making progress", async () => {
  const peer = new FakePeer();
  peer.stats = [[{ type: "inbound-rtp", kind: "audio", bytesReceived: 64 }]];
  let failures = 0;
  const stop = monitorPeerHealth(
    peer,
    "inbound-rtp",
    () => {
      failures += 1;
    },
    { disconnectGraceMs: 100, pollMs: 5, stallMs: 15 },
  );

  await pause(35);
  stop();

  assert.equal(failures, 1);
});
