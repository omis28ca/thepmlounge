"use client";

import { useCallback, useEffect, useRef, useState } from "react";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "/api";

type StationStatus = {
  listeners?: number | null;
  song?: string | null;
  online: boolean | null;
  streamUrl: string;
};

type ApiNowPlaying = {
  stream_url: string;
  stream_online: boolean;
  track: {
    artist: string;
    title: string;
  } | null;
};

type PlayerState = "idle" | "loading" | "playing" | "paused" | "error";

type PublicPlayerProps = {
  stationName: string;
  genreTag: string;
  // The server-rendered default stream URL (from PUBLIC_STREAM_URL), used
  // until the first /public/now-playing response arrives - this stack
  // deploys the same code for multiple stations, so it must never hardcode
  // any one station's stream domain.
  initialStreamUrl: string;
};

export function PublicPlayer({
  stationName,
  genreTag,
  initialStreamUrl,
}: PublicPlayerProps) {
  const audioRef = useRef<HTMLAudioElement>(null);
  const [playerState, setPlayerState] = useState<PlayerState>("idle");
  const [muted, setMuted] = useState(false);
  const [volume, setVolume] = useState(0.85);
  const defaultSong = `${stationName} Radio`;
  const [station, setStation] = useState<StationStatus>({
    listeners: null,
    song: defaultSong,
    online: null,
    streamUrl: initialStreamUrl,
  });

  const refreshStatus = useCallback(async () => {
    try {
      const response = await fetch(`${API_URL}/public/now-playing`, {
        cache: "no-store",
      });
      if (!response.ok) return;
      const data = (await response.json()) as ApiNowPlaying;
      setStation((current) => ({
        ...current,
        online: data.stream_online,
        streamUrl: data.stream_url || initialStreamUrl,
        song: data.track
          ? `${data.track.artist} — ${data.track.title}`
          : defaultSong,
      }));
    } catch {
      // The public player remains usable when metadata is temporarily unavailable.
    }
  }, [defaultSong, initialStreamUrl]);

  useEffect(() => {
    const initial = window.setTimeout(() => void refreshStatus(), 0);
    const timer = window.setInterval(refreshStatus, 30_000);
    return () => {
      window.clearTimeout(initial);
      window.clearInterval(timer);
    };
  }, [refreshStatus]);

  const beginStream = useCallback(async (startMuted = false) => {
    const audio = audioRef.current;
    if (!audio) return;
    setPlayerState("loading");
    audio.muted = startMuted;
    audio.volume = volume;
    audio.src = `${station.streamUrl}?t=${Date.now()}`;
    audio.load();
    try {
      await audio.play();
      setMuted(startMuted);
    } catch {
      setPlayerState("error");
    }
  }, [station.streamUrl, volume]);

  const togglePlayback = async () => {
    const audio = audioRef.current;
    if (!audio) return;
    if (playerState === "playing" || playerState === "loading") {
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
      setMuted(false);
      setPlayerState("paused");
      return;
    }
    await beginStream(false);
  };

  const unmute = () => {
    const audio = audioRef.current;
    if (!audio) return;
    audio.muted = false;
    setMuted(false);
  };

  const updateVolume = (nextVolume: number) => {
    setVolume(nextVolume);
    if (audioRef.current) audioRef.current.volume = nextVolume;
  };

  const trackTitle = station.song || defaultSong;

  const statusText =
    station.online === false && playerState !== "loading"
      ? "Station source is offline — tap to check again"
      : {
          idle: "Tap play to tune in",
          loading: "Connecting to the live stream…",
          playing: muted ? "Playing muted" : "Live · Connected",
          paused: "Paused",
          error: "Connection unavailable — tap to retry",
        }[playerState];
  const availabilityLabel =
    station.online === true
      ? "Live · Streaming now"
      : station.online === false
        ? "Station temporarily offline"
        : "Checking station";
  const availabilityClass =
    station.online === true
      ? "is-online"
      : station.online === false
        ? "is-offline"
        : "is-checking";

  return (
    <>
      <div className="listener-counter" aria-live="polite">
        <span className="counter-pulse" aria-hidden="true" />
        <span className="counter-label">Listening now</span>
        <strong>{station.listeners && station.listeners > 0 ? station.listeners : "—"}</strong>
        <span className="counter-suffix">
          {station.listeners === 1 ? "person" : "people"}
        </span>
      </div>

      <div className="player-frame">
        <div className="player-header">
          <div>
            <span
              className={`live-indicator ${availabilityClass}`}
              aria-hidden="true"
            />
            <span>{availabilityLabel}</span>
          </div>
          <span>{genreTag}</span>
        </div>

        <div className="radio-player">
          <p className="now-playing-label">Now playing</p>
          <p className="track-title" title={trackTitle}>
            {trackTitle}
          </p>

          <div className="player-controls">
            <button
              className={`play-button ${playerState === "playing" ? "is-playing" : ""}`}
              type="button"
              onClick={togglePlayback}
              aria-label={
                playerState === "playing"
                  ? "Pause live radio"
                  : station.online === false
                    ? "Retry live radio"
                    : "Play live radio"
              }
            >
              <span aria-hidden="true">
                {playerState === "playing" || playerState === "loading" ? "Ⅱ" : "▶"}
              </span>
            </button>

            <div className="player-control-stack">
              <label className="volume-control">
                <span aria-hidden="true">♪</span>
                <span className="sr-only">Volume</span>
                <input
                  type="range"
                  min="0"
                  max="1"
                  step="0.02"
                  value={volume}
                  onChange={(event) => updateVolume(Number(event.target.value))}
                  aria-label="Volume"
                />
              </label>
              <p
                className={`stream-status ${
                  playerState === "error" || station.online === false ? "is-error" : ""
                }`}
                aria-live="polite"
              >
                {playerState === "loading" && (
                  <span className="equalizer" aria-hidden="true">
                    <i />
                    <i />
                    <i />
                    <i />
                  </span>
                )}
                {statusText}
              </p>
            </div>
          </div>
        </div>

        <audio
          ref={audioRef}
          preload="none"
          onWaiting={() => setPlayerState("loading")}
          onPlaying={() => {
            setPlayerState("playing");
            setStation((current) => ({ ...current, online: true }));
          }}
          onPause={() =>
            setPlayerState((current) =>
              current === "playing" ? "paused" : current,
            )
          }
          onError={() => {
            setPlayerState("error");
            void refreshStatus();
          }}
          onStalled={() => setPlayerState("loading")}
        >
          <source src={station.streamUrl} type="audio/mpeg" />
        </audio>
      </div>

      {muted && (
        <div className="unmute-bar" role="status">
          <span aria-hidden="true">♪</span>
          <p>
            Music is playing—<strong>tap to unmute</strong>
          </p>
          <button type="button" onClick={unmute}>
            Unmute
          </button>
        </div>
      )}
    </>
  );
}
