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

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "/api";
const SHOW_DEMO_DATA = process.env.NODE_ENV === "development";
const LIBRARY_PAGE_SIZE = 200;
const LOOP_RENDER_LIMIT = 300;
const UPLOAD_COMPLETION_ATTEMPTS = 3;

type TrackStatus = "ready" | "analyzing" | "review" | "disabled";

type Track = {
  id: string;
  playlistEntryId?: string;
  title: string;
  artist: string;
  album?: string | null;
  durationSeconds: number;
  energy?: number | null;
  mood?: string | null;
  status: TrackStatus;
  artworkUrl?: string | null;
  failureCode?: string | null;
  failureMessage?: string | null;
  duplicateOf?: string | null;
};

type NowPlaying = {
  track: Track | null;
  elapsedSeconds: number;
  durationSeconds: number;
  online: boolean;
};

type ApiTrack = {
  id: string;
  status: string;
  enabled: boolean;
  original_filename?: string;
  artist: string | null;
  title: string | null;
  album?: string | null;
  genre?: string | null;
  duration_seconds: number | null;
  bpm?: number | null;
  failure_code: string | null;
  failure_message: string | null;
  duplicate_of: string | null;
};

type ApiPlaylistTrack = {
  id: string;
  artist: string;
  title: string;
  duration_seconds: number | null;
  status: string;
  enabled: boolean;
};

type ApiPlaylistView = {
  version: number;
  entries: Array<{
    id: string;
    position: number;
    track: ApiPlaylistTrack;
  }>;
};

type ApiQueueEntry = {
  id: string;
  mode: "play_next" | "play_now";
  status: string;
  track: ApiPlaylistTrack;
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

const DEMO_TRACKS: Track[] = [
  {
    id: "demo-1",
    title: "Ain't No Sunshine",
    artist: "Bill Withers",
    album: "Just As I Am",
    durationSeconds: 125,
    energy: 34,
    mood: "Intimate",
    status: "ready",
  },
  {
    id: "demo-2",
    title: "Misty",
    artist: "Sarah Vaughan",
    album: "Vaughan and Violins",
    durationSeconds: 181,
    energy: 22,
    mood: "Velvet",
    status: "ready",
  },
  {
    id: "demo-3",
    title: "Golden",
    artist: "Jill Scott",
    album: "Beautifully Human",
    durationSeconds: 231,
    energy: 69,
    mood: "Radiant",
    status: "ready",
  },
  {
    id: "demo-4",
    title: "Footprints",
    artist: "Wayne Shorter",
    album: "Adam's Apple",
    durationSeconds: 449,
    energy: 58,
    mood: "Searching",
    status: "ready",
  },
  {
    id: "demo-5",
    title: "Sweet Love",
    artist: "Anita Baker",
    album: "Rapture",
    durationSeconds: 266,
    energy: 44,
    mood: "Romantic",
    status: "ready",
  },
];

function mapStatus(status: string, enabled = true): TrackStatus {
  if (!enabled || status === "archived" || status === "failed") return "disabled";
  if (status === "ready") return "ready";
  if (status === "needs_review") return "review";
  return "analyzing";
}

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
    status: mapStatus(track.status, track.enabled),
    failureCode: "failure_code" in track ? track.failure_code : null,
    failureMessage: "failure_message" in track ? track.failure_message : null,
    duplicateOf: "duplicate_of" in track ? track.duplicate_of : null,
    mood:
      track.status === "needs_review"
        ? "failure_code" in track &&
          track.failure_code === "possible_duplicate"
          ? "Possible duplicate"
          : "Needs review"
        : track.status === "ready"
          ? "Ready"
          : track.status === "failed"
            ? "Failed"
            : "Analyzing",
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

export function AdminConsole() {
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
  const [priorityQueue, setPriorityQueue] = useState<Track[]>([]);
  const [search, setSearch] = useState("");
  const [activeView, setActiveView] = useState<"loop" | "library" | "journey">(
    "loop",
  );
  const [draggedTrackId, setDraggedTrackId] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [apiConnected, setApiConnected] = useState(false);
  const [editingTrack, setEditingTrack] = useState<Track | null>(null);
  const [duplicateAcknowledged, setDuplicateAcknowledged] = useState(false);
  const [showEntireLoop, setShowEntireLoop] = useState(false);
  const [editFields, setEditFields] = useState({
    title: "",
    artist: "",
    album: "",
  });
  const [savingEdit, setSavingEdit] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const libraryQueryRef = useRef({ query: "", offset: 0 });

  useEffect(() => {
    libraryQueryRef.current = { query: search, offset: libraryOffset };
  }, [libraryOffset, search]);

  const loadConsole = useCallback(async () => {
    try {
      const libraryParams = new URLSearchParams({
        limit: String(LIBRARY_PAGE_SIZE),
        offset: String(libraryQueryRef.current.offset),
      });
      if (libraryQueryRef.current.query.trim()) {
        libraryParams.set("q", libraryQueryRef.current.query.trim());
      }
      const [playlistResponse, statusResponse, queueResponse, libraryResponse] =
        await Promise.all([
          apiRequest("/admin/playlist"),
          apiRequest("/public/now-playing"),
          apiRequest("/admin/queue"),
          apiRequest(`/admin/tracks?${libraryParams.toString()}`),
        ]);
      const playlistData = (await playlistResponse.json()) as ApiPlaylistView;
      const statusData = (await statusResponse.json()) as ApiNowPlaying;
      const queueData = (await queueResponse.json()) as ApiQueueEntry[];
      const libraryData = (await libraryResponse.json()) as {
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
              status: "ready" as TrackStatus,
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
      setPriorityQueue(
        queueData.map((entry) => mapApiTrack(entry.track)),
      );
      setApiConnected(true);
    } catch {
      setApiConnected(false);
      if (SHOW_DEMO_DATA) {
        setTracks(DEMO_TRACKS);
        setLibraryTracks(DEMO_TRACKS);
        setLibraryTotal(DEMO_TRACKS.length);
        setPlaylistVersion(1);
        setNowPlaying({
          track: DEMO_TRACKS[0],
          elapsedSeconds: 76,
          durationSeconds: DEMO_TRACKS[0].durationSeconds,
          online: true,
        });
        setPriorityQueue([DEMO_TRACKS[1]]);
      }
    }
  }, []);

  const searchLibrary = useCallback(async (query: string, offset: number) => {
    const params = new URLSearchParams({
      limit: String(LIBRARY_PAGE_SIZE),
      offset: String(offset),
    });
    if (query.trim()) params.set("q", query.trim());
    const response = await apiRequest(`/admin/tracks?${params.toString()}`);
    const data = (await response.json()) as {
      items: ApiTrack[];
      total: number;
    };
    setLibraryTracks(data.items.map((track) => mapApiTrack(track)));
    setLibraryTotal(data.total);
  }, []);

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
      void searchLibrary(search, libraryOffset).catch(() => {
        setNotice("Library search could not reach the station API.");
      });
    }, 250);
    return () => window.clearTimeout(timer);
  }, [activeView, apiConnected, libraryOffset, search, searchLibrary]);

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

  const visibleTracks = useMemo(() => {
    const query = search.trim().toLowerCase();
    if (!query || (activeView === "library" && apiConnected)) {
      return displayTracks;
    }
    return displayTracks.filter((track) =>
      `${track.title} ${track.artist} ${track.album ?? ""}`
        .toLowerCase()
        .includes(query),
    );
  }, [activeView, apiConnected, displayTracks, search]);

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

  const announce = (message: string) => {
    setNotice(message);
    window.setTimeout(() => setNotice(null), 3200);
  };

  const queueTrack = async (track: Track, mode: "next" | "now") => {
    if (track.status !== "ready") {
      announce("This track must finish analysis before it can play.");
      return;
    }
    if (mode === "next") {
      setPriorityQueue((current) => [
        ...current.filter((queued) => queued.id !== track.id),
        track,
      ]);
    } else {
      setNowPlaying({
        track,
        elapsedSeconds: 0,
        durationSeconds: track.durationSeconds,
        online: true,
      });
    }
    announce(
      mode === "next"
        ? `${track.title} is queued next.`
        : `Fading into ${track.title}.`,
    );
    if (!apiConnected) return;
    try {
      await apiRequest(
        mode === "next"
          ? "/admin/queue/play-next"
          : "/admin/queue/play-now",
        {
          method: "POST",
          body: JSON.stringify({
            track_id: track.id,
          }),
        },
      );
    } catch {
      announce("The command could not reach the playout service.");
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
    if (tracks.some((entry) => entry.id === track.id)) {
      announce(`${track.title} is already in the loop.`);
      return;
    }
    if (track.status !== "ready") {
      announce("This track must finish analysis before it can enter the loop.");
      return;
    }
    if (!apiConnected) {
      setTracks((current) => [...current, track]);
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

  const archiveTrack = async (track: Track) => {
    if (!apiConnected) {
      setLibraryTracks((current) =>
        current.filter((item) => item.id !== track.id),
      );
      setTracks((current) => current.filter((item) => item.id !== track.id));
      announce(`${track.title} was archived in the preview.`);
      return;
    }
    try {
      await apiRequest(`/admin/tracks/${track.id}`, { method: "DELETE" });
      announce(`${track.title} was archived and removed from rotation.`);
      await loadConsole();
    } catch {
      announce("The track could not be archived.");
    }
  };

  const openTrackEditor = (track: Track) => {
    setEditingTrack(track);
    setDuplicateAcknowledged(false);
    setEditFields({
      title: track.title === "Untitled track" ? "" : track.title,
      artist: track.artist === "Unknown artist" ? "" : track.artist,
      album: track.album ?? "",
    });
  };

  const saveTrackMetadata = async () => {
    if (!editingTrack || !editFields.title.trim() || !editFields.artist.trim()) {
      announce("Artist and title are required before a track can be approved.");
      return;
    }
    const isPossibleDuplicate =
      editingTrack.status === "review" &&
      editingTrack.failureCode === "possible_duplicate";
    if (isPossibleDuplicate && !editingTrack.duplicateOf) {
      announce(
        "The canonical duplicate ID is missing. Refresh before approving this track.",
      );
      return;
    }
    if (isPossibleDuplicate && !duplicateAcknowledged) {
      announce("Confirm the possible duplicate before approving this track.");
      return;
    }
    setSavingEdit(true);
    if (!apiConnected) {
      const updated = {
        ...editingTrack,
        title: editFields.title.trim(),
        artist: editFields.artist.trim(),
        album: editFields.album.trim() || null,
        status: "ready" as TrackStatus,
        mood: "Ready",
      };
      setLibraryTracks((current) =>
        current.map((track) => (track.id === updated.id ? updated : track)),
      );
      setTracks((current) =>
        current.map((track) => (track.id === updated.id ? updated : track)),
      );
      setEditingTrack(null);
      setSavingEdit(false);
      announce(`${updated.title} was approved in the preview.`);
      return;
    }
    try {
      await apiRequest(`/admin/tracks/${editingTrack.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          title: editFields.title.trim(),
          artist: editFields.artist.trim(),
          album: editFields.album.trim() || null,
        }),
      });
      if (editingTrack.status === "review") {
        await apiRequest(`/admin/tracks/${editingTrack.id}/approve`, {
          method: "POST",
          body: JSON.stringify({
            acknowledge_duplicate:
              isPossibleDuplicate && duplicateAcknowledged,
          }),
        });
      }
      setEditingTrack(null);
      announce(
        editingTrack.status === "review"
          ? "Metadata saved and track approved for rotation."
          : "Track metadata saved.",
      );
      await loadConsole();
    } catch {
      announce("The metadata could not be saved.");
    } finally {
      setSavingEdit(false);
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
          `${selectedFiles.length} file${selectedFiles.length === 1 ? "" : "s"} staged for analysis.`,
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
          `${succeeded} uploaded; ${unconfirmedFiles.length} left intact with status unconfirmed. Refresh the library before retrying.${failedFiles.length ? ` ${failedFiles.length} failed before finalization.` : ""}`,
        );
      } else {
        announce(
          failedFiles.length
            ? `${succeeded} uploaded; ${failedFiles.length} failed before finalization and can be selected again.`
            : `${succeeded} uploads entered the analysis queue.`,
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
  const progress =
    currentTrack && nowPlaying.durationSeconds > 0
      ? Math.min(100, (nowPlaying.elapsedSeconds / nowPlaying.durationSeconds) * 100)
      : 0;

  return (
    <main className="admin-shell">
      <header className="admin-topbar">
        <Link className="admin-brand" href="/">
          <span className="admin-brand-mark">Z</span>
          <span>
            Zoom Black Magic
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
          <a className="sign-out-link" href="/auth/logout">
            Sign out
          </a>
        </div>
      </header>

      <div className="admin-layout">
        <aside className="admin-sidebar" aria-label="Studio sections">
          <button
            className={activeView === "loop" ? "active" : ""}
            onClick={() => setActiveView("loop")}
            type="button"
          >
            <span aria-hidden="true">◉</span>
            Live loop
          </button>
          <button
            className={activeView === "library" ? "active" : ""}
            onClick={() => setActiveView("library")}
            type="button"
          >
            <span aria-hidden="true">♫</span>
            Library
          </button>
          <button
            className={activeView === "journey" ? "active" : ""}
            onClick={() => setActiveView("journey")}
            type="button"
          >
            <span aria-hidden="true">✦</span>
            Journey
          </button>
          <div className="sidebar-spacer" />
          <a href="#imports">
            <span aria-hidden="true">⇧</span>
            Add music
          </a>
        </aside>

        <div className="admin-workspace">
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
                  <span>ZBM</span>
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

            <article className="up-next-card">
              <div className="card-heading">
                <span>Priority queue</span>
                <small>{priorityQueue.length} waiting</small>
              </div>
              {priorityQueue.length > 0 ? (
                <div className="priority-track">
                  <span className="track-number">01</span>
                  <div>
                    <strong>{priorityQueue[0].title}</strong>
                    <p>{priorityQueue[0].artist}</p>
                  </div>
                  <span>{formatDuration(priorityQueue[0].durationSeconds)}</span>
                </div>
              ) : (
                <p className="empty-message">
                  The loop will continue unless you queue a request.
                </p>
              )}
              <div className="queue-note">
                <span aria-hidden="true">↳</span>
                Play Next finishes the current song. Play Now uses a short fade.
              </div>
            </article>
          </section>

          <section
            className={`workspace-panel ${activeView === "journey" ? "journey-panel" : ""}`}
          >
            <div className="panel-heading">
              <div>
                <p className="eyebrow">
                  {activeView === "library"
                    ? "Music library"
                    : activeView === "journey"
                      ? "AI-assisted sequencing"
                      : "Main loop"}
                </p>
                <h2>
                  {activeView === "library"
                    ? `${libraryTotal.toLocaleString()} library tracks`
                    : activeView === "journey"
                      ? "Shape an emotional journey"
                      : "Playing in this order"}
                </h2>
              </div>
              {activeView !== "journey" && (
                <label className="track-search">
                  <span aria-hidden="true">⌕</span>
                  <input
                    value={search}
                    onChange={(event) => {
                      setSearch(event.target.value);
                      if (activeView === "library") setLibraryOffset(0);
                    }}
                    placeholder="Search title, artist, album"
                    aria-label="Search tracks"
                  />
                </label>
              )}
            </div>

            {activeView === "journey" ? (
              <JourneyPanel />
            ) : (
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
                    <span>Track</span>
                    <span>Mood</span>
                    <span>Energy</span>
                    <span>Duration</span>
                    <span>Actions</span>
                  </div>
                  {visibleTracks.length > 0 ? (
                    renderedTracks.map((track, index) => (
                    <div
                      className={`track-row ${draggedTrackId === track.id ? "dragging" : ""}`}
                      key={track.id}
                      draggable={loopReorderEnabled}
                      onDragStart={() => setDraggedTrackId(track.id)}
                      onDragEnd={() => setDraggedTrackId(null)}
                      onDragOver={(event) => event.preventDefault()}
                      onDrop={(event) => handleDrop(event, track.id)}
                    >
                      <button
                        className="drag-handle"
                        type="button"
                        aria-label={`Reorder ${track.title}`}
                        title={
                          activeView !== "loop"
                            ? "Reorder from the main loop view"
                            : loopReorderEnabled
                            ? "Drag to reorder"
                            : "Load and display the complete loop to reorder"
                        }
                        disabled={!loopReorderEnabled}
                      >
                        ⠿
                      </button>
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
                      <span className="mood-tag">{track.mood ?? "Unrated"}</span>
                      <span className="energy-meter">
                        <i style={{ width: `${track.energy ?? 0}%` }} />
                        <small>{track.energy ?? "—"}</small>
                      </span>
                      <span className="duration-cell">
                        {formatDuration(track.durationSeconds)}
                      </span>
                      <div className="track-actions">
                        {activeView === "library" ? (
                          <>
                            <button
                              type="button"
                              onClick={() => void addToLoop(track)}
                              title="Add to the main loop"
                            >
                              Add
                            </button>
                            <button
                              type="button"
                              onClick={() => void queueTrack(track, "next")}
                              title="Play next"
                            >
                              Next
                            </button>
                            <button
                              type="button"
                              onClick={() => void queueTrack(track, "now")}
                              title="Fade into this track now"
                            >
                              Now
                            </button>
                            <button
                              type="button"
                              onClick={() => openTrackEditor(track)}
                              title="Review or edit track metadata"
                            >
                              Edit
                            </button>
                          </>
                        ) : (
                          <>
                            <button
                              type="button"
                              onClick={() => void queueTrack(track, "next")}
                              title="Play next"
                            >
                              Next
                            </button>
                            <button
                              type="button"
                              onClick={() => void queueTrack(track, "now")}
                              title="Fade into this track now"
                            >
                              Now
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
                      <h3>Your library is ready for its first song.</h3>
                      <p>
                        Upload MP3s and they will be identified, analyzed, and
                        normalized before entering the loop.
                      </p>
                      <button
                        type="button"
                        onClick={() => fileInputRef.current?.click()}
                      >
                        Choose MP3 files
                      </button>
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
                        onClick={() =>
                          setLibraryOffset((current) =>
                            Math.max(0, current - LIBRARY_PAGE_SIZE),
                          )
                        }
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
                        onClick={() =>
                          setLibraryOffset(
                            (current) => current + LIBRARY_PAGE_SIZE,
                          )
                        }
                      >
                        Next
                      </button>
                    </nav>
                  )}
              </>
            )}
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
                Files process three at a time, and finalization is retry-safe.
                Originals stay private while recognition, loudness, and
                duplicate checks run in the background.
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

      {editingTrack && (
        <div
          className="track-editor-backdrop"
          role="presentation"
          onMouseDown={(event) => {
            if (event.currentTarget === event.target && !savingEdit) {
              setEditingTrack(null);
            }
          }}
        >
          <form
            className="track-editor"
            role="dialog"
            aria-modal="true"
            aria-label={`Edit ${editingTrack.title}`}
            onSubmit={(event) => {
              event.preventDefault();
              void saveTrackMetadata();
            }}
          >
            <div className="track-editor-heading">
              <div>
                <p className="eyebrow">Metadata review</p>
                <h2>Make the record recognizable.</h2>
              </div>
              <button
                type="button"
                aria-label="Close metadata editor"
                onClick={() => setEditingTrack(null)}
                disabled={savingEdit}
              >
                ×
              </button>
            </div>
            <p className="track-editor-note">
              Correct uncertain recognition here. Saving a “Needs review” track
              approves it for the main loop.
            </p>
            {editingTrack.status === "review" &&
              editingTrack.failureCode === "possible_duplicate" && (
                <div className="duplicate-review-warning">
                  <strong>Possible duplicate detected</strong>
                  <p>
                    {editingTrack.failureMessage ??
                      "Audio analysis found a likely match already in the library."}
                  </p>
                  <span>Canonical track ID</span>
                  <code>{editingTrack.duplicateOf ?? "Unavailable"}</code>
                  <label className="duplicate-acknowledgement">
                    <input
                      type="checkbox"
                      checked={duplicateAcknowledged}
                      onChange={(event) =>
                        setDuplicateAcknowledged(event.target.checked)
                      }
                      disabled={savingEdit || !editingTrack.duplicateOf}
                    />
                    <span>
                      I reviewed this match and intend to keep and approve this
                      separate track.
                    </span>
                  </label>
                </div>
              )}
            {editingTrack.failureMessage &&
              editingTrack.failureCode !== "possible_duplicate" && (
                <p className="track-review-reason">
                  <strong>Review reason:</strong> {editingTrack.failureMessage}
                </p>
              )}
            <label>
              Artist
              <input
                value={editFields.artist}
                onChange={(event) =>
                  setEditFields((current) => ({
                    ...current,
                    artist: event.target.value,
                  }))
                }
                maxLength={255}
                autoComplete="off"
                required
              />
            </label>
            <label>
              Title
              <input
                value={editFields.title}
                onChange={(event) =>
                  setEditFields((current) => ({
                    ...current,
                    title: event.target.value,
                  }))
                }
                maxLength={255}
                autoComplete="off"
                required
              />
            </label>
            <label>
              Album <span>optional</span>
              <input
                value={editFields.album}
                onChange={(event) =>
                  setEditFields((current) => ({
                    ...current,
                    album: event.target.value,
                  }))
                }
                maxLength={255}
                autoComplete="off"
              />
            </label>
            <div className="track-editor-actions">
              <button
                className="archive-track-button"
                type="button"
                onClick={() => {
                  const track = editingTrack;
                  setEditingTrack(null);
                  void archiveTrack(track);
                }}
                disabled={savingEdit}
              >
                Archive track
              </button>
              <span />
              <button
                type="button"
                onClick={() => setEditingTrack(null)}
                disabled={savingEdit}
              >
                Cancel
              </button>
              <button
                className="save-track-button"
                type="submit"
                disabled={
                  savingEdit ||
                  (editingTrack.status === "review" &&
                    editingTrack.failureCode === "possible_duplicate" &&
                    (!editingTrack.duplicateOf || !duplicateAcknowledged))
                }
              >
                {savingEdit
                  ? "Saving…"
                  : editingTrack.status === "review"
                    ? "Approve track"
                    : "Save metadata"}
              </button>
            </div>
          </form>
        </div>
      )}

      {notice && (
        <div className="console-toast" role="status">
          <span aria-hidden="true">✓</span>
          {notice}
        </div>
      )}
    </main>
  );
}

function JourneyPanel() {
  const [shape, setShape] = useState("warm-rise");
  const [length, setLength] = useState("90");

  return (
    <div className="journey-builder">
      <div className="journey-copy">
        <span className="journey-symbol" aria-hidden="true">✦</span>
        <p className="eyebrow">Human-directed intelligence</p>
        <h3>Set the feeling. Keep the final say.</h3>
        <p>
          Journey mode plans ahead from analyzed mood, energy, tempo, era, and
          recent airplay. It never interrupts manual Play Next or Play Now
          commands. The controls below preserve the intended design while the
          music-analysis model is being introduced.
        </p>
      </div>
      <div className="journey-controls">
        <label>
          Emotional shape
          <select value={shape} onChange={(event) => setShape(event.target.value)}>
            <option value="warm-rise">Warm welcome → soulful lift</option>
            <option value="late-descent">Late-night slow descent</option>
            <option value="reflective-release">Reflective → radiant release</option>
            <option value="romantic">Romantic and unhurried</option>
          </select>
        </label>
        <label>
          Plan length
          <select value={length} onChange={(event) => setLength(event.target.value)}>
            <option value="60">About 1 hour</option>
            <option value="90">About 90 minutes</option>
            <option value="180">About 3 hours</option>
          </select>
        </label>
        <div className="journey-curve" aria-label="Emotional energy curve">
          {[22, 28, 35, 44, 58, 71, 79, 74, 61, 48, 36, 28].map(
            (height, index) => (
              <i key={`${height}-${index}`} style={{ height: `${height}%` }} />
            ),
          )}
        </div>
        <button
          type="button"
          className="journey-generate"
          disabled
        >
          Available after mood analysis is enabled
        </button>
        <p className="journey-result">
          Planned drafts will always appear in the main loop for review before
          they can go live.
        </p>
      </div>
    </div>
  );
}
