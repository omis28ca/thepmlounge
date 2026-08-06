"use client";

import {
  ChangeEvent,
  DragEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import Link from "next/link";
import { StudioMicBar } from "./StudioMicBar";
import {
  applyLibraryFilter,
  bulkAddNotice,
  selectableTracks,
  type LibraryFilter,
} from "../lib/library-controls";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "/api";
const SHOW_DEMO_DATA = process.env.NODE_ENV === "development";
const LIBRARY_PAGE_SIZE = 200;
const LOOP_RENDER_LIMIT = 300;
const UPLOAD_COMPLETION_ATTEMPTS = 3;

type Track = {
  id: string;
  playlistEntryId?: string;
  title: string;
  artist: string;
  album?: string | null;
  durationSeconds: number;
  artworkUrl?: string | null;
};

type NowPlaying = {
  track: Track | null;
  elapsedSeconds: number;
  durationSeconds: number;
  online: boolean;
};

type ApiTrack = {
  id: string;
  original_filename?: string;
  artist: string | null;
  title: string | null;
  album?: string | null;
  duration_seconds: number | null;
};

type ApiPlaylistTrack = {
  id: string;
  artist: string;
  title: string;
  duration_seconds: number | null;
};

type ApiPlaylistView = {
  version: number;
  entries: Array<{
    id: string;
    position: number;
    track: ApiPlaylistTrack;
  }>;
};

type ApiNowPlaying = {
  stream_online: boolean;
  track: {
    id: string;
    artist: string;
    title: string;
    album?: string | null;
  } | null;
  progress_seconds: number | null;
};

type ApiUpload = {
  job_id: string;
  mode: "single" | "multipart";
  required_headers: Record<string, string>;
  upload_url: string | null;
  part_size_bytes: number | null;
  parts: Array<{ part_number: number; url: string }>;
};

type ApiBulkPlaylistResponse = {
  added_count: number;
  already_present_count: number;
  playlist: ApiPlaylistView;
};

const DEMO_TRACKS: Track[] = [
  {
    id: "demo-1",
    title: "Ain't No Sunshine",
    artist: "Bill Withers",
    album: "Just As I Am",
    durationSeconds: 125,
  },
  {
    id: "demo-2",
    title: "Misty",
    artist: "Sarah Vaughan",
    album: "Vaughan and Violins",
    durationSeconds: 181,
  },
  {
    id: "demo-3",
    title: "Golden",
    artist: "Jill Scott",
    album: "Beautifully Human",
    durationSeconds: 231,
  },
  {
    id: "demo-4",
    title: "Footprints",
    artist: "Wayne Shorter",
    album: "Adam's Apple",
    durationSeconds: 449,
  },
  {
    id: "demo-5",
    title: "Sweet Love",
    artist: "Anita Baker",
    album: "Rapture",
    durationSeconds: 266,
  },
];

function mapApiTrack(
  track: ApiTrack | ApiPlaylistTrack,
  playlistEntryId?: string,
): Track {
  const fallbackFilename =
    "original_filename" in track
      ? track.original_filename?.replace(/\.mp3$/i, "")
      : undefined;
  return {
    id: track.id,
    playlistEntryId,
    title: track.title || fallbackFilename || "Untitled track",
    artist: track.artist || "Unknown artist",
    album: "album" in track ? track.album : null,
    durationSeconds: track.duration_seconds ?? 0,
  };
}

function formatDuration(totalSeconds: number) {
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = Math.max(0, Math.floor(totalSeconds % 60));
  return `${minutes}:${seconds.toString().padStart(2, "0")}`;
}

function uploadContentType(file: File) {
  return ["audio/mpeg", "audio/mp3", "application/octet-stream"].includes(
    file.type,
  )
    ? file.type
    : "audio/mpeg";
}

function wait(milliseconds: number) {
  return new Promise((resolve) => window.setTimeout(resolve, milliseconds));
}

class UploadStatusUnconfirmedError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "UploadStatusUnconfirmedError";
  }
}

async function apiRequest(path: string, init?: RequestInit) {
  const headers = new Headers(init?.headers);
  if (init?.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const method = (init?.method ?? "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    headers.set("X-ZBM-CSRF", "1");
  }
  const response = await fetch(`${API_URL}${path}`, {
    ...init,
    headers,
    cache: "no-store",
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(detail || `Request failed with ${response.status}`);
  }
  return response;
}

type AdminConsoleProps = {
  stationName: string;
  initials: string;
  onLogout: () => void;
};

export function AdminConsole({ stationName, initials, onLogout }: AdminConsoleProps) {
  const [tracks, setTracks] = useState<Track[]>([]);
  const [libraryTracks, setLibraryTracks] = useState<Track[]>([]);
  const [libraryTotal, setLibraryTotal] = useState(0);
  const [libraryOffset, setLibraryOffset] = useState(0);
  const [playlistVersion, setPlaylistVersion] = useState(1);
  const [nowPlaying, setNowPlaying] = useState<NowPlaying>({
    track: null,
    elapsedSeconds: 0,
    durationSeconds: 0,
    online: false,
  });
  const [search, setSearch] = useState("");
  const [libraryFilter, setLibraryFilter] =
    useState<LibraryFilter>("all");
  const [selectedTrackIds, setSelectedTrackIds] = useState<Set<string>>(
    () => new Set(),
  );
  const [bulkAdding, setBulkAdding] = useState(false);
  const [activeView, setActiveView] = useState<"loop" | "library">("loop");
  const [draggedTrackId, setDraggedTrackId] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [apiConnected, setApiConnected] = useState(false);
  const [showEntireLoop, setShowEntireLoop] = useState(false);
  const [deletingTrackId, setDeletingTrackId] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const selectAllRef = useRef<HTMLInputElement>(null);
  const libraryQueryRef = useRef<{
    query: string;
    offset: number;
    filter: LibraryFilter;
  }>({ query: "", offset: 0, filter: "all" });
  const reportedFailedTrackIds = useRef(new Set<string>());

  useEffect(() => {
    libraryQueryRef.current = {
      query: search,
      offset: libraryOffset,
      filter: libraryFilter,
    };
  }, [libraryFilter, libraryOffset, search]);

  const loadConsole = useCallback(async () => {
    try {
      const libraryParams = new URLSearchParams({
        limit: String(LIBRARY_PAGE_SIZE),
        offset: String(libraryQueryRef.current.offset),
        status: "ready",
      });
      if (libraryQueryRef.current.query.trim()) {
        libraryParams.set("q", libraryQueryRef.current.query.trim());
      }
      applyLibraryFilter(libraryParams, libraryQueryRef.current.filter);
      const [playlistResponse, statusResponse, libraryResponse, failedResponse] =
        await Promise.all([
          apiRequest("/admin/playlist"),
          apiRequest("/public/now-playing"),
          apiRequest(`/admin/tracks?${libraryParams.toString()}`),
          apiRequest("/admin/tracks?status=failed&limit=20"),
        ]);
      const playlistData = (await playlistResponse.json()) as ApiPlaylistView;
      const statusData = (await statusResponse.json()) as ApiNowPlaying;
      const libraryData = (await libraryResponse.json()) as {
        items: ApiTrack[];
        total: number;
      };
      const failedData = (await failedResponse.json()) as {
        items: ApiTrack[];
        total: number;
      };
      const loadedTracks = playlistData.entries.map((entry) =>
        mapApiTrack(entry.track, entry.id),
      );
      const loadedLibrary = libraryData.items.map((track) => mapApiTrack(track));
      const knownCurrent = statusData.track
        ? [...loadedTracks, ...loadedLibrary].find(
            (track) => track.id === statusData.track?.id,
          )
        : null;
      const currentTrack = statusData.track
        ? {
            ...(knownCurrent ?? {
              id: statusData.track.id,
              durationSeconds: 0,
            }),
            title: statusData.track.title,
            artist: statusData.track.artist,
            album: statusData.track.album,
          }
        : null;

      setTracks(loadedTracks);
      setLibraryTracks(loadedLibrary);
      setLibraryTotal(libraryData.total);
      setPlaylistVersion(playlistData.version);
      setNowPlaying({
        track: currentTrack,
        elapsedSeconds: statusData.progress_seconds ?? 0,
        durationSeconds: currentTrack?.durationSeconds ?? 0,
        online: statusData.stream_online,
      });
      setApiConnected(true);
      const newlyFailed = failedData.items.filter(
        (track) => !reportedFailedTrackIds.current.has(track.id),
      );
      failedData.items.forEach((track) =>
        reportedFailedTrackIds.current.add(track.id),
      );
      if (newlyFailed.length > 0) {
        const names = newlyFailed
          .slice(0, 2)
          .map((track) => mapApiTrack(track).title)
          .join(", ");
        const remaining = Math.max(0, newlyFailed.length - 2);
        setNotice(
          `Could not use ${names}${remaining > 0 ? ` and ${remaining} more` : ""}.`,
        );
        window.setTimeout(() => setNotice(null), 6000);
      }
    } catch {
      setApiConnected(false);
      if (SHOW_DEMO_DATA) {
        setTracks(
          DEMO_TRACKS.slice(0, 2).map((track) => ({
            ...track,
            playlistEntryId: `preview-${track.id}`,
          })),
        );
        setLibraryTracks(DEMO_TRACKS);
        setLibraryTotal(DEMO_TRACKS.length);
        setPlaylistVersion(1);
        setNowPlaying({
          track: DEMO_TRACKS[0],
          elapsedSeconds: 76,
          durationSeconds: DEMO_TRACKS[0].durationSeconds,
          online: true,
        });
      }
    }
  }, []);

  const searchLibrary = useCallback(
    async (query: string, offset: number, filter: LibraryFilter) => {
      const params = new URLSearchParams({
        limit: String(LIBRARY_PAGE_SIZE),
        offset: String(offset),
        status: "ready",
      });
      if (query.trim()) params.set("q", query.trim());
      applyLibraryFilter(params, filter);
      const response = await apiRequest(`/admin/tracks?${params.toString()}`);
      const data = (await response.json()) as {
        items: ApiTrack[];
        total: number;
      };
      setLibraryTracks(data.items.map((track) => mapApiTrack(track)));
      setLibraryTotal(data.total);
    },
    [],
  );

  useEffect(() => {
    const initial = window.setTimeout(() => void loadConsole(), 0);
    const refresh = window.setInterval(() => void loadConsole(), 30_000);
    return () => {
      window.clearTimeout(initial);
      window.clearInterval(refresh);
    };
  }, [loadConsole]);

  useEffect(() => {
    if (activeView !== "library" || !apiConnected) return;
    const timer = window.setTimeout(() => {
      void searchLibrary(search, libraryOffset, libraryFilter).catch(() => {
        setNotice("Library search could not reach the station API.");
      });
    }, 250);
    return () => window.clearTimeout(timer);
  }, [
    activeView,
    apiConnected,
    libraryFilter,
    libraryOffset,
    search,
    searchLibrary,
  ]);

  useEffect(() => {
    if (!nowPlaying.online || !nowPlaying.track) return;
    const timer = window.setInterval(() => {
      setNowPlaying((current) => ({
        ...current,
        elapsedSeconds:
          current.durationSeconds > 0
            ? Math.min(current.durationSeconds, current.elapsedSeconds + 1)
            : current.elapsedSeconds + 1,
      }));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [nowPlaying.online, nowPlaying.track]);

  const displayTracks = activeView === "library" ? libraryTracks : tracks;
  const loopTrackIds = useMemo(
    () => new Set(tracks.map((track) => track.id)),
    [tracks],
  );

  const visibleTracks = useMemo(() => {
    const query = search.trim().toLowerCase();
    if (activeView === "library" && apiConnected) {
      return displayTracks;
    }
    return displayTracks.filter((track) => {
      const matchesQuery =
        !query ||
        `${track.title} ${track.artist} ${track.album ?? ""}`
          .toLowerCase()
          .includes(query);
      if (!matchesQuery || activeView !== "library") return matchesQuery;
      if (libraryFilter === "not-in-loop") return !loopTrackIds.has(track.id);
      if (libraryFilter === "in-loop") return loopTrackIds.has(track.id);
      return true;
    });
  }, [
    activeView,
    apiConnected,
    displayTracks,
    libraryFilter,
    loopTrackIds,
    search,
  ]);

  const loopSearchActive =
    activeView === "loop" && search.trim().length > 0;
  const loopIsTruncated =
    activeView === "loop" &&
    !showEntireLoop &&
    visibleTracks.length > LOOP_RENDER_LIMIT;
  const renderedTracks = loopIsTruncated
    ? visibleTracks.slice(0, LOOP_RENDER_LIMIT)
    : visibleTracks;
  const loopReorderEnabled =
    activeView === "loop" && !loopSearchActive && !loopIsTruncated;
  const selectableLibraryTracks = useMemo(
    () =>
      activeView === "library"
        ? selectableTracks(renderedTracks, loopTrackIds)
        : [],
    [activeView, loopTrackIds, renderedTracks],
  );
  const selectedShownTrackIds = useMemo(
    () =>
      new Set(
        selectableLibraryTracks
          .filter((track) => selectedTrackIds.has(track.id))
          .map((track) => track.id),
      ),
    [selectableLibraryTracks, selectedTrackIds],
  );
  const allShownSelected =
    selectableLibraryTracks.length > 0 &&
    selectedShownTrackIds.size === selectableLibraryTracks.length;
  const someShownSelected = selectedShownTrackIds.size > 0;

  useEffect(() => {
    if (selectAllRef.current) {
      selectAllRef.current.indeterminate =
        someShownSelected && !allShownSelected;
    }
  }, [allShownSelected, someShownSelected]);

  const announce = (message: string) => {
    setNotice(message);
    window.setTimeout(() => setNotice(null), 3200);
  };

  const playNow = async (track: Track) => {
    if (!apiConnected) {
      const loopTrack = {
        ...track,
        playlistEntryId: track.playlistEntryId ?? `preview-${track.id}`,
      };
      setTracks((current) => [
        loopTrack,
        ...current.filter((item) => item.id !== track.id),
      ]);
      setNowPlaying({
        track: loopTrack,
        elapsedSeconds: 0,
        durationSeconds: track.durationSeconds,
        online: true,
      });
      announce(`Playing ${track.title} now.`);
      return;
    }
    try {
      await apiRequest("/admin/queue/play-now", {
        method: "POST",
        body: JSON.stringify({
          track_id: track.id,
        }),
      });
      announce(`Playing ${track.title} now.`);
      await loadConsole();
    } catch {
      announce("This song could not start. Please try again.");
      await loadConsole();
    }
  };

  const commitReorder = async (nextTracks: Track[]) => {
    setTracks(nextTracks);
    if (!apiConnected) return;
    const entryIds = nextTracks.map((track) => track.playlistEntryId);
    if (entryIds.some((entryId) => !entryId)) {
      announce("The playlist changed. Refresh and try the reorder again.");
      await loadConsole();
      return;
    }
    try {
      const response = await apiRequest("/admin/playlist/order", {
        method: "PUT",
        body: JSON.stringify({
          entry_ids: entryIds,
          version: playlistVersion,
        }),
      });
      const data = (await response.json()) as ApiPlaylistView;
      setPlaylistVersion(data.version);
    } catch {
      announce("The new order could not be saved.");
      await loadConsole();
    }
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>, targetTrackId: string) => {
    event.preventDefault();
    if (!draggedTrackId || draggedTrackId === targetTrackId) return;
    const fromIndex = tracks.findIndex((track) => track.id === draggedTrackId);
    const toIndex = tracks.findIndex((track) => track.id === targetTrackId);
    if (fromIndex < 0 || toIndex < 0) return;
    const nextTracks = [...tracks];
    const [moved] = nextTracks.splice(fromIndex, 1);
    nextTracks.splice(toIndex, 0, moved);
    setDraggedTrackId(null);
    void commitReorder(nextTracks);
  };

  const addToLoop = async (track: Track) => {
    if (loopTrackIds.has(track.id)) {
      announce(`${track.title} is already in the loop.`);
      return;
    }
    if (!apiConnected) {
      setTracks((current) => [
        ...current,
        {
          ...track,
          playlistEntryId: track.playlistEntryId ?? `preview-${track.id}`,
        },
      ]);
      announce(`${track.title} was added to the loop preview.`);
      return;
    }
    try {
      await apiRequest("/admin/playlist/entries", {
        method: "POST",
        body: JSON.stringify({ track_id: track.id }),
      });
      announce(`${track.title} was added to the main loop.`);
      await loadConsole();
    } catch {
      announce("The track could not be added to the loop.");
    }
  };

  const removeFromLoop = async (track: Track) => {
    if (!track.playlistEntryId) return;
    if (!apiConnected) {
      setTracks((current) => current.filter((item) => item.id !== track.id));
      announce(`${track.title} was removed from the loop preview.`);
      return;
    }
    try {
      await apiRequest(`/admin/playlist/entries/${track.playlistEntryId}`, {
        method: "DELETE",
      });
      announce(`${track.title} was removed from the loop.`);
      await loadConsole();
    } catch {
      announce("The track could not be removed from the loop.");
    }
  };

  const addSelectedToLoop = async () => {
    const selectedTracks = libraryTracks.filter(
      (track) =>
        selectedTrackIds.has(track.id) && !loopTrackIds.has(track.id),
    );
    if (selectedTracks.length === 0) {
      announce("Select at least one song that is not already in the loop.");
      return;
    }

    setBulkAdding(true);
    if (!apiConnected) {
      setTracks((current) => {
        const existingIds = new Set(current.map((track) => track.id));
        return [
          ...current,
          ...selectedTracks
            .filter((track) => !existingIds.has(track.id))
            .map((track) => ({
              ...track,
              playlistEntryId: track.playlistEntryId ?? `preview-${track.id}`,
            })),
        ];
      });
      setSelectedTrackIds(new Set());
      setBulkAdding(false);
      announce(
        `${selectedTracks.length} song${selectedTracks.length === 1 ? "" : "s"} added to the loop preview.`,
      );
      return;
    }

    try {
      const response = await apiRequest("/admin/playlist/entries/bulk", {
        method: "POST",
        body: JSON.stringify({
          track_ids: selectedTracks.map((track) => track.id),
        }),
      });
      const data = (await response.json()) as ApiBulkPlaylistResponse;
      const added = data.added_count ?? selectedTracks.length;
      const alreadyPresent = data.already_present_count ?? 0;
      if (data.playlist) {
        setTracks(
          data.playlist.entries.map((entry) =>
            mapApiTrack(entry.track, entry.id),
          ),
        );
        setPlaylistVersion(data.playlist.version);
      }
      setSelectedTrackIds(new Set());
      announce(bulkAddNotice(added, alreadyPresent));
      await loadConsole();
    } catch {
      announce("The selected songs could not be added. Please try again.");
    } finally {
      setBulkAdding(false);
    }
  };

  const toggleTrackSelection = (trackId: string, selected: boolean) => {
    setSelectedTrackIds((current) => {
      const next = new Set(current);
      if (selected) next.add(trackId);
      else next.delete(trackId);
      return next;
    });
  };

  const toggleAllShown = (selected: boolean) => {
    setSelectedTrackIds(
      selected
        ? new Set(selectableLibraryTracks.map((track) => track.id))
        : new Set(),
    );
  };

  const deleteFromLibrary = async (track: Track) => {
    if (nowPlaying.track?.id === track.id) {
      announce(`Wait until ${track.title} finishes before deleting it.`);
      return;
    }
    if (
      !window.confirm(
        `Permanently delete “${track.title}”?\n\nThis removes the MP3 from storage and cannot be undone.`,
      )
    ) {
      return;
    }
    if (!apiConnected) {
      announce("The station must be connected before a song can be deleted.");
      return;
    }

    setDeletingTrackId(track.id);
    try {
      await apiRequest(`/admin/tracks/${track.id}`, { method: "DELETE" });
      if (libraryTracks.length === 1 && libraryOffset > 0) {
        const previousOffset = Math.max(0, libraryOffset - LIBRARY_PAGE_SIZE);
        setLibraryOffset(previousOffset);
        libraryQueryRef.current = {
          query: libraryQueryRef.current.query,
          offset: previousOffset,
          filter: libraryQueryRef.current.filter,
        };
      }
      announce(`${track.title} was permanently deleted.`);
      await loadConsole();
    } catch {
      announce("The song could not be deleted. It is still in your library.");
    } finally {
      setDeletingTrackId(null);
    }
  };

  const completeUpload = async (
    jobId: string,
    completedParts: Array<{ part_number: number; etag: string }>,
  ) => {
    const requestBody = JSON.stringify({ parts: completedParts });
    for (let attempt = 1; attempt <= UPLOAD_COMPLETION_ATTEMPTS; attempt += 1) {
      try {
        await apiRequest(`/admin/uploads/${jobId}/complete`, {
          method: "POST",
          body: requestBody,
        });
        return;
      } catch {
        if (attempt < UPLOAD_COMPLETION_ATTEMPTS) {
          await wait(250 * attempt);
        }
      }
    }
    throw new UploadStatusUnconfirmedError(
      "The server did not confirm upload finalization.",
    );
  };

  const uploadOneFile = async (file: File) => {
    let upload: ApiUpload | null = null;
    let completionStarted = false;
    let safeToAbort = false;
    try {
      const response = await apiRequest("/admin/uploads/initiate", {
        method: "POST",
        body: JSON.stringify({
          filename: file.name,
          content_type: uploadContentType(file),
          size_bytes: file.size,
        }),
      });
      upload = (await response.json()) as ApiUpload;

      const completedParts: Array<{ part_number: number; etag: string }> = [];
      if (upload.mode === "single") {
        if (!upload.upload_url) {
          throw new UploadStatusUnconfirmedError(
            "The server did not provide a usable upload URL.",
          );
        }
        let putResponse: Response;
        try {
          putResponse = await fetch(upload.upload_url, {
            method: "PUT",
            headers: upload.required_headers,
            body: file,
          });
        } catch {
          throw new UploadStatusUnconfirmedError(
            "The object upload response was lost.",
          );
        }
        if (!putResponse.ok) {
          safeToAbort = true;
          throw new Error("Object upload failed");
        }
      } else {
        if (!upload.part_size_bytes || upload.parts.length === 0) {
          throw new UploadStatusUnconfirmedError(
            "The server did not provide usable multipart details.",
          );
        }
        for (const part of upload.parts) {
          const start = (part.part_number - 1) * upload.part_size_bytes;
          const end = Math.min(file.size, start + upload.part_size_bytes);
          let partResponse: Response;
          try {
            partResponse = await fetch(part.url, {
              method: "PUT",
              body: file.slice(start, end),
            });
          } catch {
            throw new UploadStatusUnconfirmedError(
              "A multipart upload response was lost.",
            );
          }
          if (!partResponse.ok) {
            safeToAbort = true;
            throw new Error("Multipart upload failed");
          }
          const etag = partResponse.headers.get("ETag");
          if (!etag) {
            throw new UploadStatusUnconfirmedError(
              "The uploaded part could not be confirmed.",
            );
          }
          completedParts.push({ part_number: part.part_number, etag });
        }
      }

      completionStarted = true;
      await completeUpload(upload.job_id, completedParts);
    } catch (error) {
      if (upload?.job_id && !completionStarted && safeToAbort) {
        await apiRequest(`/admin/uploads/${upload.job_id}`, {
          method: "DELETE",
        }).catch(() => undefined);
      }
      throw error;
    }
  };

  const uploadFiles = async (files: FileList | File[]) => {
    const selectedFiles = Array.from(files).filter(
      (file) =>
        file.type === "audio/mpeg" ||
        file.name.toLowerCase().endsWith(".mp3"),
    );
    if (selectedFiles.length === 0) {
      announce("Choose one or more MP3 files.");
      return;
    }
    setUploading(true);
    setUploadProgress(`0 / ${selectedFiles.length}`);
    if (!apiConnected) {
      window.setTimeout(() => {
        setUploading(false);
        setUploadProgress("");
        announce(
          `${selectedFiles.length} song${selectedFiles.length === 1 ? "" : "s"} added. They will appear in the library shortly.`,
        );
      }, 700);
      return;
    }
    try {
      let cursor = 0;
      let processed = 0;
      let succeeded = 0;
      const failedFiles: string[] = [];
      const unconfirmedFiles: string[] = [];
      const worker = async () => {
        while (cursor < selectedFiles.length) {
          const fileIndex = cursor;
          cursor += 1;
          const file = selectedFiles[fileIndex];
          try {
            await uploadOneFile(file);
            succeeded += 1;
          } catch (error) {
            if (error instanceof UploadStatusUnconfirmedError) {
              unconfirmedFiles.push(file.name);
            } else {
              failedFiles.push(file.name);
            }
          } finally {
            processed += 1;
            setUploadProgress(`${processed} / ${selectedFiles.length}`);
          }
        }
      };
      const concurrency = Math.min(3, selectedFiles.length);
      await Promise.all(
        Array.from({ length: concurrency }, () => worker()),
      );
      if (unconfirmedFiles.length > 0) {
        announce(
          `${succeeded} uploaded. ${unconfirmedFiles.length} could not be confirmed; wait and refresh before trying those again.${failedFiles.length ? ` ${failedFiles.length} could not be used.` : ""}`,
        );
      } else {
        announce(
          failedFiles.length
            ? `${succeeded} uploaded; ${failedFiles.length} could not be used and can be selected again.`
            : `${succeeded} song${succeeded === 1 ? "" : "s"} uploaded. They will appear in the library shortly.`,
        );
      }
      await loadConsole();
    } catch {
      announce("An upload stopped before completion. You can safely retry it.");
    } finally {
      setUploading(false);
      setUploadProgress("");
    }
  };

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    if (event.target.files) void uploadFiles(event.target.files);
    event.target.value = "";
  };

  const currentTrack = nowPlaying.track;
  const currentLoopIndex = currentTrack
    ? tracks.findIndex((track) => track.id === currentTrack.id)
    : -1;
  const nextTrack =
    tracks.length > 0
      ? tracks[(currentLoopIndex >= 0 ? currentLoopIndex + 1 : 0) % tracks.length]
      : null;
  const progress =
    currentTrack && nowPlaying.durationSeconds > 0
      ? Math.min(100, (nowPlaying.elapsedSeconds / nowPlaying.durationSeconds) * 100)
      : 0;

  return (
    <main className="admin-shell">
      <header className="admin-topbar">
        <Link className="admin-brand" href="/">
          <span className="admin-brand-mark">{initials.charAt(0)}</span>
          <span>
            {stationName}
            <small>Studio Console</small>
          </span>
        </Link>
        <div className="admin-topbar-actions">
          <span className={`connection-pill ${apiConnected ? "connected" : ""}`}>
            <i aria-hidden="true" />
            {apiConnected
              ? "System connected"
              : SHOW_DEMO_DATA
                ? "Preview data"
                : "API unavailable"}
          </span>
          <Link className="view-station-link" href="/" target="_blank">
            View station ↗
          </Link>
          <button
            className="sign-out-link"
            onClick={() => {
              void apiRequest("/admin/logout", { method: "POST" }).finally(onLogout);
            }}
            type="button"
          >
            Sign out
          </button>
        </div>
      </header>

      <div className="admin-layout">
        <aside className="admin-sidebar" aria-label="Studio sections">
          <button
            className={activeView === "loop" ? "active" : ""}
            onClick={() => {
              setActiveView("loop");
              setSelectedTrackIds(new Set());
            }}
            type="button"
          >
            <span aria-hidden="true">◉</span>
            Live loop
          </button>
          <button
            className={activeView === "library" ? "active" : ""}
            onClick={() => {
              setActiveView("library");
              setSelectedTrackIds(new Set());
            }}
            type="button"
          >
            <span aria-hidden="true">♫</span>
            Library
          </button>
          <div className="sidebar-spacer" />
          <a href="#imports">
            <span aria-hidden="true">⇧</span>
            Add music
          </a>
        </aside>

        <div className="admin-workspace">
          <StudioMicBar
            nowTitle={currentTrack?.title ?? "Waiting for playout"}
            nowArtist={currentTrack?.artist ?? stationName}
            nextTitle={nextTrack?.title ?? "Loop continues automatically"}
          />
          <section className="console-intro">
            <div>
              <p className="eyebrow">Continuous broadcast</p>
              <h1>
                Your station, <em>at a glance.</em>
              </h1>
            </div>
            <button
              className="upload-button"
              type="button"
              onClick={() => fileInputRef.current?.click()}
              disabled={uploading}
            >
              <span aria-hidden="true">＋</span>
              {uploading ? `Uploading ${uploadProgress}` : "Add music"}
            </button>
            <input
              ref={fileInputRef}
              className="visually-hidden-input"
              type="file"
              accept=".mp3,audio/mpeg"
              multiple
              onChange={handleFileChange}
            />
          </section>

          <section className="live-control-grid">
            <article className="now-playing-card">
              <div className="card-heading">
                <span>
                  <i className="live-dot" aria-hidden="true" />
                  Live now
                </span>
                <button type="button" onClick={() => void loadConsole()}>
                  Refresh
                </button>
              </div>
              <div className="now-playing-content">
                <div className="album-art" aria-hidden="true">
                  <div className="album-grooves" />
                  <span>{initials}</span>
                </div>
                <div className="now-playing-copy">
                  <p>On air</p>
                  <h2>{currentTrack?.title ?? "Nothing playing"}</h2>
                  <h3>{currentTrack?.artist ?? "Waiting for the playout engine"}</h3>
                  <div className="playback-timeline" aria-label="Track progress">
                    <span style={{ width: `${progress}%` }} />
                  </div>
                  <div className="time-row">
                    <span>{formatDuration(nowPlaying.elapsedSeconds)}</span>
                    <span>
                      {formatDuration(
                        nowPlaying.durationSeconds || currentTrack?.durationSeconds || 0,
                      )}
                    </span>
                  </div>
                </div>
              </div>
            </article>
          </section>

          <section className="workspace-panel">
            <div className="panel-heading">
              <div>
                <p className="eyebrow">
                  {activeView === "library" ? "Music library" : "Main loop"}
                </p>
                <h2>
                  {activeView === "library"
                    ? `${(
                        apiConnected ? libraryTotal : visibleTracks.length
                      ).toLocaleString()} songs`
                    : "Playing in this order"}
                </h2>
              </div>
              <label className="track-search">
                <span aria-hidden="true">⌕</span>
                <input
                  value={search}
                  onChange={(event) => {
                    setSearch(event.target.value);
                    if (activeView === "library") {
                      setLibraryOffset(0);
                      setSelectedTrackIds(new Set());
                    }
                  }}
                  placeholder="Search title, artist, album, or filename"
                  aria-label="Search songs by title, artist, album, or filename"
                />
              </label>
            </div>

            {activeView === "library" && (
              <div className="library-controls">
                <div
                  className="library-filters"
                  role="group"
                  aria-label="Filter songs by loop status"
                >
                  <span>Show songs</span>
                  <div>
                    {(
                      [
                        ["all", "All songs"],
                        ["not-in-loop", "Not in loop"],
                        ["in-loop", "In loop"],
                      ] as Array<[LibraryFilter, string]>
                    ).map(([value, label]) => (
                      <button
                        className={libraryFilter === value ? "active" : ""}
                        type="button"
                        aria-pressed={libraryFilter === value}
                        key={value}
                        onClick={() => {
                          setLibraryFilter(value);
                          setLibraryOffset(0);
                          setSelectedTrackIds(new Set());
                        }}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="library-bulk-actions" aria-busy={bulkAdding}>
                  <label className="select-all-shown">
                    <input
                      ref={selectAllRef}
                      type="checkbox"
                      checked={allShownSelected}
                      disabled={
                        selectableLibraryTracks.length === 0 || bulkAdding
                      }
                      onChange={(event) =>
                        toggleAllShown(event.target.checked)
                      }
                    />
                    <span>Select all shown</span>
                  </label>
                  <span className="selection-count" aria-live="polite">
                    {selectedShownTrackIds.size} selected
                  </span>
                  <button
                    className="add-selected-button"
                    type="button"
                    disabled={selectedShownTrackIds.size === 0 || bulkAdding}
                    onClick={() => void addSelectedToLoop()}
                  >
                    {bulkAdding
                      ? "Adding songs…"
                      : `Add selected to loop (${selectedShownTrackIds.size})`}
                  </button>
                </div>
              </div>
            )}

            <>
                {activeView === "loop" &&
                  (loopSearchActive || tracks.length > LOOP_RENDER_LIMIT) && (
                    <div className="loop-render-guard" role="status">
                      <div>
                        <strong>
                          {loopSearchActive
                            ? `Search is showing ${visibleTracks.length.toLocaleString()} of ${tracks.length.toLocaleString()} loop tracks.`
                            : loopIsTruncated
                              ? `Showing the first ${LOOP_RENDER_LIMIT.toLocaleString()} of ${visibleTracks.length.toLocaleString()} loop tracks.`
                              : `All ${tracks.length.toLocaleString()} loop tracks are loaded.`}
                        </strong>
                        <span>
                          {loopSearchActive
                            ? "Clear the search to restore full-loop drag reorder."
                            : loopIsTruncated
                              ? "Full-loop drag reorder is paused to keep the console responsive."
                              : "Drag reorder now covers the complete loop."}
                        </span>
                      </div>
                      <button
                        type="button"
                        onClick={() => {
                          if (loopSearchActive) {
                            setSearch("");
                          } else {
                            setShowEntireLoop((current) => !current);
                          }
                        }}
                      >
                        {loopSearchActive
                          ? "Clear search"
                          : loopIsTruncated
                            ? "Load entire loop"
                            : "Use compact view"}
                      </button>
                    </div>
                  )}
                <div className="track-list">
                  <div className="track-list-header" aria-hidden="true">
                    <span />
                    <span>Song</span>
                    <span>Duration</span>
                    <span>Actions</span>
                  </div>
                  {visibleTracks.length > 0 ? (
                    renderedTracks.map((track, index) => (
                    <div
                      className={`track-row ${draggedTrackId === track.id ? "dragging" : ""} ${selectedShownTrackIds.has(track.id) ? "selected" : ""}`}
                      key={track.id}
                      draggable={loopReorderEnabled}
                      onDragStart={() => setDraggedTrackId(track.id)}
                      onDragEnd={() => setDraggedTrackId(null)}
                      onDragOver={(event) => event.preventDefault()}
                      onDrop={(event) => handleDrop(event, track.id)}
                    >
                      {activeView === "loop" ? (
                        <button
                          className="drag-handle"
                          type="button"
                          aria-label={`Reorder ${track.title}`}
                          title={
                            loopReorderEnabled
                              ? "Drag to reorder"
                              : "Load and display the complete loop to reorder"
                          }
                          disabled={!loopReorderEnabled}
                        >
                          ⠿
                        </button>
                      ) : (
                        <label className="track-select">
                          <input
                            type="checkbox"
                            checked={selectedShownTrackIds.has(track.id)}
                            disabled={loopTrackIds.has(track.id) || bulkAdding}
                            onChange={(event) =>
                              toggleTrackSelection(
                                track.id,
                                event.target.checked,
                              )
                            }
                          />
                          <span className="sr-only">
                            {loopTrackIds.has(track.id)
                              ? `${track.title} is already in the loop`
                              : `Select ${track.title}`}
                          </span>
                        </label>
                      )}
                      <div className="track-identity">
                        <span className="mini-art" aria-hidden="true">
                          {String(
                            index +
                              1 +
                              (activeView === "library" ? libraryOffset : 0),
                          ).padStart(2, "0")}
                        </span>
                        <span>
                          <strong>{track.title}</strong>
                          <small>
                            {track.artist}
                            {track.album ? ` · ${track.album}` : ""}
                          </small>
                        </span>
                      </div>
                      <span className="duration-cell">
                        {formatDuration(track.durationSeconds)}
                      </span>
                      <div className="track-actions">
                        {activeView === "library" ? (
                          <>
                            <button
                              className="add-loop-button"
                              type="button"
                              onClick={() => void addToLoop(track)}
                              title="Add to the main loop"
                              disabled={loopTrackIds.has(track.id) || bulkAdding}
                            >
                              {loopTrackIds.has(track.id)
                                ? "In loop"
                                : "Add to loop"}
                            </button>
                            <button
                              className="play-now-button"
                              type="button"
                              onClick={() => void playNow(track)}
                              title="Fade into this track now"
                            >
                              Play now
                            </button>
                            <button
                              className="delete-track-button"
                              type="button"
                              onClick={() => void deleteFromLibrary(track)}
                              title={
                                currentTrack?.id === track.id
                                  ? "Wait until this song finishes"
                                  : "Permanently delete this song"
                              }
                              disabled={
                                deletingTrackId === track.id ||
                                currentTrack?.id === track.id
                              }
                            >
                              {deletingTrackId === track.id
                                ? "Deleting…"
                                : currentTrack?.id === track.id
                                  ? "On air"
                                  : "Delete"}
                            </button>
                          </>
                        ) : (
                          <>
                            <button
                              className="play-now-button"
                              type="button"
                              onClick={() => void playNow(track)}
                              title="Fade into this track now"
                            >
                              Play now
                            </button>
                            <button
                              type="button"
                              onClick={() => void removeFromLoop(track)}
                              title="Remove from the loop"
                            >
                              Remove
                            </button>
                          </>
                        )}
                      </div>
                    </div>
                    ))
                  ) : (
                    <div className="library-empty-state">
                      <span aria-hidden="true">♫</span>
                      {activeView === "library" &&
                      (search.trim() || libraryFilter !== "all") ? (
                        <>
                          <h3>No songs match this view.</h3>
                          <p>
                            Try another search, or show all songs in the
                            library.
                          </p>
                          <button
                            type="button"
                            onClick={() => {
                              setSearch("");
                              setLibraryFilter("all");
                              setLibraryOffset(0);
                              setSelectedTrackIds(new Set());
                            }}
                          >
                            Clear search and filters
                          </button>
                        </>
                      ) : (
                        <>
                          <h3>Your library is ready for its first song.</h3>
                          <p>
                            Upload MP3s here. The station prepares their volume
                            automatically, then you choose Add to loop or Play
                            now.
                          </p>
                          <button
                            type="button"
                            onClick={() => fileInputRef.current?.click()}
                          >
                            Choose MP3 files
                          </button>
                        </>
                      )}
                    </div>
                  )}
                </div>
                {activeView === "library" &&
                  apiConnected &&
                  libraryTotal > LIBRARY_PAGE_SIZE && (
                    <nav
                      className="library-pagination"
                      aria-label="Library pages"
                    >
                      <button
                        type="button"
                        disabled={libraryOffset === 0}
                        onClick={() => {
                          setSelectedTrackIds(new Set());
                          setLibraryOffset((current) =>
                            Math.max(0, current - LIBRARY_PAGE_SIZE),
                          );
                        }}
                      >
                        Previous
                      </button>
                      <span>
                        {libraryOffset + 1}–
                        {Math.min(
                          libraryOffset + LIBRARY_PAGE_SIZE,
                          libraryTotal,
                        )}{" "}
                        of {libraryTotal.toLocaleString()}
                      </span>
                      <button
                        type="button"
                        disabled={
                          libraryOffset + LIBRARY_PAGE_SIZE >= libraryTotal
                        }
                        onClick={() => {
                          setSelectedTrackIds(new Set());
                          setLibraryOffset(
                            (current) => current + LIBRARY_PAGE_SIZE,
                          );
                        }}
                      >
                        Next page
                      </button>
                    </nav>
                  )}
              </>
          </section>

          <section
            className="drop-zone"
            id="imports"
            onDragOver={(event) => event.preventDefault()}
            onDrop={(event) => {
              event.preventDefault();
              void uploadFiles(event.dataTransfer.files);
            }}
          >
            <span className="drop-zone-icon" aria-hidden="true">⇧</span>
            <div>
              <h2>Drop a batch of MP3s here</h2>
              <p>
                Upload as many songs as you need. They will appear in the
                library when they are ready to play.
              </p>
            </div>
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              disabled={uploading}
            >
              Browse files
            </button>
          </section>
        </div>
      </div>

      {notice && (
        <div className="console-toast" role="status">
          <span aria-hidden="true">✓</span>
          {notice}
        </div>
      )}
    </main>
  );
}
