import assert from "node:assert/strict";
import test from "node:test";

import {
  PushToTalkLatch,
  stopMediaTracks,
} from "../app/lib/push-to-talk.ts";

test("the first press starts a hold and duplicate keydown repeats are ignored", () => {
  const latch = new PushToTalkLatch();

  const keydown = latch.press();
  assert.equal(typeof keydown, "number");
  assert.equal(latch.isHeld(), true);
  assert.equal(latch.isHeld(keydown), true);

  assert.equal(latch.press(), null, "key repeat must not restart a hold");
  assert.equal(latch.isHeld(keydown), true);
});

test("early release invalidates asynchronous microphone startup", async () => {
  const latch = new PushToTalkLatch();
  const generation = latch.press();
  assert.equal(typeof generation, "number");

  let finishOpening;
  const opening = new Promise((resolve) => {
    finishOpening = resolve;
  });
  const startup = (async () => {
    const stream = await opening;
    if (!latch.isHeld(generation)) stopMediaTracks(stream);
  })();

  assert.equal(latch.release(), true);
  const stops = [0, 0];
  finishOpening({
    getTracks: () => stops.map((_, index) => ({ stop: () => (stops[index] += 1) })),
  });
  await startup;

  assert.deepEqual(stops, [1, 1]);
});

test("pointer release clears the hold and the next press has a new generation", () => {
  const latch = new PushToTalkLatch();
  const pointerDown = latch.press();
  assert.equal(typeof pointerDown, "number");

  assert.equal(latch.release(), true);
  assert.equal(latch.release(), false, "a duplicate release is harmless");
  assert.equal(latch.isHeld(pointerDown), false);

  const nextPointerDown = latch.press();
  assert.equal(typeof nextPointerDown, "number");
  assert.notEqual(nextPointerDown, pointerDown);
  assert.equal(latch.isHeld(pointerDown), false);
  assert.equal(latch.isHeld(nextPointerDown), true);
});

test("track cleanup stops every track and accepts an empty stream", () => {
  const stops = [0, 0, 0];
  stopMediaTracks({
    getTracks: () => stops.map((_, index) => ({ stop: () => (stops[index] += 1) })),
  });
  stopMediaTracks(null);

  assert.deepEqual(stops, [1, 1, 1]);
});
