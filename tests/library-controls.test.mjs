import assert from "node:assert/strict";
import test from "node:test";

import {
  applyLibraryFilter,
  bulkAddNotice,
  selectableTracks,
} from "../app/lib/library-controls.ts";

test("maps loop filters to the server query without changing all songs", () => {
  const all = new URLSearchParams({ status: "ready" });
  const outsideLoop = new URLSearchParams({ status: "ready" });
  const insideLoop = new URLSearchParams({ status: "ready" });

  applyLibraryFilter(all, "all");
  applyLibraryFilter(outsideLoop, "not-in-loop");
  applyLibraryFilter(insideLoop, "in-loop");

  assert.equal(all.has("in_loop"), false);
  assert.equal(outsideLoop.get("in_loop"), "false");
  assert.equal(insideLoop.get("in_loop"), "true");
});

test("select all eligibility excludes songs already in the loop", () => {
  const shown = [{ id: "one" }, { id: "two" }, { id: "three" }];
  const eligible = selectableTracks(shown, new Set(["two"]));

  assert.deepEqual(
    eligible.map((track) => track.id),
    ["one", "three"],
  );
});

test("bulk add feedback reports added and skipped songs clearly", () => {
  assert.equal(bulkAddNotice(1, 0), "1 song added to the loop.");
  assert.equal(
    bulkAddNotice(47, 2),
    "47 songs added; 2 were already in the loop.",
  );
});
