export type LibraryFilter = "all" | "not-in-loop" | "in-loop";

export function applyLibraryFilter(
  params: URLSearchParams,
  filter: LibraryFilter,
) {
  if (filter === "not-in-loop") params.set("in_loop", "false");
  if (filter === "in-loop") params.set("in_loop", "true");
}

export function selectableTracks<T extends { id: string }>(
  visibleTracks: readonly T[],
  loopTrackIds: ReadonlySet<string>,
) {
  return visibleTracks.filter((track) => !loopTrackIds.has(track.id));
}

export function bulkAddNotice(added: number, alreadyPresent: number) {
  if (alreadyPresent > 0) {
    return `${added} song${added === 1 ? "" : "s"} added; ${alreadyPresent} ${alreadyPresent === 1 ? "was" : "were"} already in the loop.`;
  }
  return `${added} song${added === 1 ? "" : "s"} added to the loop.`;
}
