"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { WhepReceiver } from "../lib/whep-receiver";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "/api";
const OUTPUT_STORAGE_KEY = "zbm-studio-monitor-output-v1";
const VOLUME_STORAGE_KEY = "zbm-studio-monitor-volume-v1";
const RECONNECT_DELAYS = [1_500, 3_000, 5_000, 10_000];

type MonitorToken = {
  token: string;
  whep_url: string;
  expires_at: string;
  turn: { urls: string[]; username: string; credential: string };
};

type MonitorStatus =
  | "idle"
  | "connecting"
  | "listening"
  | "reconnecting"
  | "error"
  | "unsupported";

type OutputPreference = {
  mode: "default" | "headphones";
  deviceId: string;
  label: string;
};

type SinkAudioElement = HTMLAudioElement & {
  setSinkId?: (sinkId: string) => Promise<void>;
};

type OutputMediaDevices = MediaDevices & {
  selectAudioOutput?: (options?: { deviceId?: string }) => Promise<MediaDeviceInfo>;
};

const DEFAULT_OUTPUT: OutputPreference = {
  mode: "default",
  deviceId: "",
  label: "System output",
};

function outputDevices(devices: MediaDeviceInfo[]) {
  return devices.filter((device) => device.kind === "audiooutput" && device.deviceId);
}

function monitorError(error: unknown) {
  if (error instanceof DOMException && error.name === "NotAllowedError") {
    return "Chrome needs permission to play through that output. Choose the headphones again.";
  }
  return error instanceof Error ? error.message : "The live music monitor could not connect.";
}

function readOutputPreference() {
  try {
    const saved = JSON.parse(localStorage.getItem(OUTPUT_STORAGE_KEY) ?? "null") as
      | Partial<OutputPreference>
      | null;
    if (
      saved?.mode === "headphones" &&
      typeof saved.deviceId === "string" &&
      saved.deviceId
    ) {
      return {
        mode: "headphones" as const,
        deviceId: saved.deviceId,
        label:
          typeof saved.label === "string" && saved.label
            ? saved.label
            : "Preferred headphones",
      };
    }
  } catch {
    // A private browser window can block storage; system output still works.
  }
  return DEFAULT_OUTPUT;
}

function readVolume() {
  try {
    const stored = localStorage.getItem(VOLUME_STORAGE_KEY);
    if (stored !== null) {
      const saved = Number(stored);
      if (Number.isFinite(saved) && saved >= 0 && saved <= 1) return saved;
    }
  } catch {
    // Use the comfortable default when storage is unavailable.
  }
  return 0.8;
}

async function requestMonitorToken() {
  const response = await fetch(`${API_URL}/admin/studio/monitor-token`, {
    method: "POST",
    headers: { "X-ZBM-CSRF": "1" },
    cache: "no-store",
  });
  if (!response.ok) {
    let message = "The station is not ready for live monitoring.";
    try {
      const payload = (await response.json()) as { detail?: string };
      if (payload.detail) message = payload.detail;
    } catch {
      // Keep the plain-language fallback.
    }
    throw new Error(message);
  }
  return (await response.json()) as MonitorToken;
}

export function StudioMonitor({ micLive }: { micLive: boolean }) {
  const [status, setStatus] = useState<MonitorStatus>("idle");
  const [message, setMessage] = useState("Hear the music with very little delay.");
  const [listeningRequested, setListeningRequested] = useState(false);
  const [volume, setVolume] = useState(0.8);
  const [outputPreference, setOutputPreference] =
    useState<OutputPreference>(DEFAULT_OUTPUT);
  const [activeOutputMode, setActiveOutputMode] =
    useState<OutputPreference["mode"]>("default");
  const [availableOutputs, setAvailableOutputs] = useState<MediaDeviceInfo[]>([]);
  const [choosingOutput, setChoosingOutput] = useState(false);
  const [outputMessage, setOutputMessage] = useState("");

  const audioRef = useRef<SinkAudioElement | null>(null);
  const receiverRef = useRef<WhepReceiver | null>(null);
  const reconnectTimerRef = useRef<number | null>(null);
  const reconnectAttemptRef = useRef(0);
  const connectionSequenceRef = useRef(0);
  const mountedRef = useRef(true);
  const desiredRef = useRef(false);
  const outputPreferenceRef = useRef<OutputPreference>(DEFAULT_OUTPUT);
  const activeOutputModeRef = useRef<OutputPreference["mode"]>("default");
  const volumeRef = useRef(0.8);
  const connectRef = useRef<(reconnecting?: boolean) => Promise<void>>(async () => {});

  const supportsSinkSelection =
    typeof window !== "undefined" &&
    "setSinkId" in HTMLMediaElement.prototype;
  const supportsOutputPicker =
    typeof navigator !== "undefined" &&
    typeof (navigator.mediaDevices as OutputMediaDevices | undefined)?.selectAudioOutput ===
      "function";

  const refreshOutputs = useCallback(async () => {
    if (!navigator.mediaDevices?.enumerateDevices) return [];
    try {
      const outputs = outputDevices(await navigator.mediaDevices.enumerateDevices());
      if (mountedRef.current) setAvailableOutputs(outputs);
      return outputs;
    } catch {
      // Output selection is optional; system output remains available.
      return [];
    }
  }, []);

  const clearReconnect = useCallback(() => {
    if (reconnectTimerRef.current !== null) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
  }, []);

  const releaseReceiver = useCallback(async () => {
    const receiver = receiverRef.current;
    receiverRef.current = null;
    await receiver?.close();
    const audio = audioRef.current;
    if (audio) {
      audio.pause();
      audio.srcObject = null;
    }
  }, []);

  const applyOutputDevice = useCallback(
    async (preference: OutputPreference) => {
      const audio = audioRef.current;
      if (!audio) return "default" as const;
      if (!supportsSinkSelection || !audio.setSinkId) {
        setOutputMessage(
          preference.mode === "headphones"
            ? "This browser uses the computer's system output."
            : "",
        );
        setActiveOutputMode("default");
        activeOutputModeRef.current = "default";
        return "default" as const;
      }
      try {
        await audio.setSinkId(preference.mode === "headphones" ? preference.deviceId : "");
        setOutputMessage("");
        setActiveOutputMode(preference.mode);
        activeOutputModeRef.current = preference.mode;
        return preference.mode;
      } catch {
        try {
          await audio.setSinkId("");
        } catch {
          // The browser already falls back to its system output.
        }
        setOutputMessage("Saved headphones are unavailable. Using system output.");
        setActiveOutputMode("default");
        activeOutputModeRef.current = "default";
        return "default" as const;
      }
    },
    [supportsSinkSelection],
  );

  const scheduleReconnect = useCallback(
    (reason?: string) => {
      if (!desiredRef.current || !mountedRef.current) return;
      clearReconnect();
      const attempt = reconnectAttemptRef.current;
      const delay = RECONNECT_DELAYS[Math.min(attempt, RECONNECT_DELAYS.length - 1)];
      reconnectAttemptRef.current += 1;
      setStatus("reconnecting");
      setMessage(
        reason
          ? `${reason} Trying again automatically…`
          : "Live music paused. Trying again automatically…",
      );
      reconnectTimerRef.current = window.setTimeout(
        () => void connectRef.current(true),
        delay,
      );
    },
    [clearReconnect],
  );

  const connectMonitor = useCallback(
    async (reconnecting = false) => {
      if (!desiredRef.current) return;
      if (!("RTCPeerConnection" in window)) {
        desiredRef.current = false;
        setListeningRequested(false);
        setStatus("unsupported");
        setMessage("Use a current Chrome, Edge, Firefox, or Safari browser.");
        return;
      }

      clearReconnect();
      const sequence = connectionSequenceRef.current + 1;
      connectionSequenceRef.current = sequence;
      await releaseReceiver();
      if (!desiredRef.current || sequence !== connectionSequenceRef.current) return;
      setStatus(reconnecting ? "reconnecting" : "connecting");
      setMessage(reconnecting ? "Reconnecting live music…" : "Connecting live music…");

      try {
        const session = await requestMonitorToken();
        if (!desiredRef.current || sequence !== connectionSequenceRef.current) return;
        const receiver = new WhepReceiver({
          url: session.whep_url,
          token: session.token,
          turn: session.turn,
          onDisconnected: () => {
            if (sequence === connectionSequenceRef.current) {
              connectionSequenceRef.current += 1;
              void releaseReceiver();
              scheduleReconnect();
            }
          },
        });
        receiverRef.current = receiver;
        const stream = await receiver.connect();
        if (!desiredRef.current || sequence !== connectionSequenceRef.current) {
          await receiver.close();
          return;
        }

        const audio = audioRef.current;
        if (!audio) throw new Error("The music player is unavailable.");
        audio.srcObject = stream;
        audio.volume = volumeRef.current;
        const outputMode = await applyOutputDevice(outputPreferenceRef.current);
        await audio.play();
        if (!desiredRef.current || sequence !== connectionSequenceRef.current) return;
        reconnectAttemptRef.current = 0;
        setStatus("listening");
        setMessage(
          micLive && outputMode !== "headphones"
            ? "Muted while the microphone is live to prevent speaker feedback."
            : `Near-live music is playing through ${
                outputMode === "headphones"
                  ? outputPreferenceRef.current.label
                  : "system output"
              }.`,
        );
      } catch (error) {
        if (!desiredRef.current || sequence !== connectionSequenceRef.current) return;
        await releaseReceiver();
        const denied = error instanceof DOMException && error.name === "NotAllowedError";
        if (denied) {
          desiredRef.current = false;
          setListeningRequested(false);
          setStatus("error");
          setMessage("Press Hear live music again so Chrome can start the sound.");
          return;
        }
        scheduleReconnect(monitorError(error));
      }
    }, [applyOutputDevice, clearReconnect, micLive, releaseReceiver, scheduleReconnect],
  );

  useEffect(() => {
    connectRef.current = connectMonitor;
  }, [connectMonitor]);

  useEffect(() => {
    mountedRef.current = true;
    const restorePreferences = window.setTimeout(() => {
      const savedOutput = readOutputPreference();
      const savedVolume = readVolume();
      setOutputPreference(savedOutput);
      outputPreferenceRef.current = savedOutput;
      setVolume(savedVolume);
      volumeRef.current = savedVolume;
      void refreshOutputs();
    }, 0);
    return () => {
      window.clearTimeout(restorePreferences);
      mountedRef.current = false;
      desiredRef.current = false;
      connectionSequenceRef.current += 1;
      clearReconnect();
      void releaseReceiver();
    };
  }, [clearReconnect, refreshOutputs, releaseReceiver]);

  useEffect(() => {
    const mutedForSafety = micLive && activeOutputModeRef.current !== "headphones";
    if (status === "listening") {
      setMessage(
        mutedForSafety
          ? "Muted while the microphone is live to prevent speaker feedback."
          : `Near-live music is playing through ${
              activeOutputModeRef.current === "headphones"
                ? outputPreferenceRef.current.label
                : "system output"
            }.`,
      );
    }
  }, [micLive, status]);

  useEffect(() => {
    if (!navigator.mediaDevices?.addEventListener) return;
    const onDeviceChange = async () => {
      const outputs = await refreshOutputs();
      const preference = outputPreferenceRef.current;
      if (preference.mode !== "headphones") return;
      const headphonesDetected = outputs.some(
        (device) => device.deviceId === preference.deviceId,
      );
      if (headphonesDetected) {
        if (activeOutputModeRef.current === "headphones") return;
        await applyOutputDevice(preference);
        return;
      }

      const audio = audioRef.current;
      try {
        await audio?.setSinkId?.("");
      } catch {
        // Browsers automatically return to system output when a device disappears.
      }
      activeOutputModeRef.current = "default";
      setActiveOutputMode("default");
      setOutputMessage("Headphones disconnected. Using system output safely.");
    };
    navigator.mediaDevices.addEventListener("devicechange", onDeviceChange);
    return () => navigator.mediaDevices.removeEventListener("devicechange", onDeviceChange);
  }, [applyOutputDevice, refreshOutputs]);

  const startListening = useCallback(() => {
    desiredRef.current = true;
    reconnectAttemptRef.current = 0;
    setListeningRequested(true);
    void connectMonitor(false);
  }, [connectMonitor]);

  const stopListening = useCallback(() => {
    desiredRef.current = false;
    connectionSequenceRef.current += 1;
    reconnectAttemptRef.current = 0;
    clearReconnect();
    setListeningRequested(false);
    setStatus("idle");
    setMessage("Hear the music with very little delay.");
    void releaseReceiver();
  }, [clearReconnect, releaseReceiver]);

  const saveOutputPreference = useCallback(
    async (preference: OutputPreference) => {
      setOutputPreference(preference);
      outputPreferenceRef.current = preference;
      try {
        localStorage.setItem(OUTPUT_STORAGE_KEY, JSON.stringify(preference));
      } catch {
        // The choice still works for this page visit.
      }
      const mode = await applyOutputDevice(preference);
      if (status === "listening") {
        setMessage(
          micLive && mode !== "headphones"
            ? "Muted while the microphone is live to prevent speaker feedback."
            : `Near-live music is playing through ${
                mode === "headphones" ? preference.label : "system output"
              }.`,
        );
      }
    },
    [applyOutputDevice, micLive, status],
  );

  const chooseHeadphones = useCallback(async () => {
    setChoosingOutput(true);
    setOutputMessage("");
    try {
      const mediaDevices = navigator.mediaDevices as OutputMediaDevices;
      if (!mediaDevices.selectAudioOutput) {
        setOutputMessage("Choose an output from the list.");
        await refreshOutputs();
        return;
      }
      const chosen = await mediaDevices.selectAudioOutput();
      await saveOutputPreference({
        mode: "headphones",
        deviceId: chosen.deviceId,
        label: chosen.label || "Preferred headphones",
      });
      await refreshOutputs();
    } catch (error) {
      if (!(error instanceof DOMException && error.name === "NotAllowedError")) {
        setOutputMessage(monitorError(error));
      }
    } finally {
      setChoosingOutput(false);
    }
  }, [refreshOutputs, saveOutputPreference]);

  const changeVolume = useCallback((nextVolume: number) => {
    setVolume(nextVolume);
    volumeRef.current = nextVolume;
    if (audioRef.current) audioRef.current.volume = nextVolume;
    try {
      localStorage.setItem(VOLUME_STORAGE_KEY, String(nextVolume));
    } catch {
      // Volume still applies for this page visit.
    }
  }, []);

  const mutedForMic =
    micLive && listeningRequested && activeOutputMode !== "headphones";
  const statusLabel =
    status === "listening"
      ? mutedForMic
        ? "MUTED FOR MIC"
        : "LISTENING"
      : status === "connecting"
        ? "CONNECTING"
        : status === "reconnecting"
          ? "RECONNECTING"
          : status === "unsupported"
            ? "NOT SUPPORTED"
            : status === "error"
              ? "NEEDS ATTENTION"
              : "MONITOR OFF";
  const fallbackOutputs = availableOutputs.filter(
    (device) => device.deviceId !== "default" && device.label,
  );

  return (
    <div
      className={`studio-monitor monitor-${status} ${mutedForMic ? "monitor-safety-muted" : ""}`}
    >
      <audio ref={audioRef} autoPlay playsInline muted={mutedForMic} />
      <div className="studio-monitor-copy">
        <span className="studio-mic-kicker">Live music monitor</span>
        <strong>Headphones strongly recommended</strong>
        <small>Your microphone is never played back to you.</small>
      </div>

      <div className="studio-monitor-state" aria-live="polite">
        <span className="studio-monitor-status">
          <i aria-hidden="true" />
          {statusLabel}
        </span>
        <span>{message}</span>
      </div>

      <button
        className="studio-monitor-toggle"
        type="button"
        onClick={listeningRequested ? stopListening : startListening}
        aria-pressed={listeningRequested}
      >
        <span aria-hidden="true">{listeningRequested ? "■" : "▶"}</span>
        {listeningRequested ? "Stop listening" : "Hear live music"}
      </button>

      <label className="studio-monitor-volume">
        <span>Monitor volume</span>
        <input
          type="range"
          min="0"
          max="100"
          step="5"
          value={Math.round(volume * 100)}
          onChange={(event) => changeVolume(Number(event.target.value) / 100)}
          aria-valuetext={`${Math.round(volume * 100)} percent`}
        />
      </label>

      <div className="studio-monitor-output">
        <span>
          {activeOutputMode === "headphones"
            ? outputPreference.label
            : "System output"}
        </span>
        {supportsSinkSelection ? (
          <div>
            <button type="button" disabled={choosingOutput} onClick={chooseHeadphones}>
              {choosingOutput
                ? "Opening…"
                : outputPreference.mode === "headphones"
                  ? "Change headphones"
                  : "Choose headphones"}
            </button>
            {outputPreference.mode === "headphones" && (
              <button
                type="button"
                onClick={() => void saveOutputPreference(DEFAULT_OUTPUT)}
              >
                Use system output
              </button>
            )}
          </div>
        ) : (
          <small>Change output in the computer&apos;s sound settings.</small>
        )}
        {supportsSinkSelection && !supportsOutputPicker && fallbackOutputs.length > 0 && (
          <select
            aria-label="Choose monitor headphones"
            value={outputPreference.mode === "headphones" ? outputPreference.deviceId : ""}
            onChange={(event) => {
              const device = fallbackOutputs.find(
                (candidate) => candidate.deviceId === event.target.value,
              );
              if (device) {
                void saveOutputPreference({
                  mode: "headphones",
                  deviceId: device.deviceId,
                  label: device.label || "Preferred headphones",
                });
              }
            }}
          >
            <option value="">System output</option>
            {fallbackOutputs.map((device) => (
              <option key={device.deviceId} value={device.deviceId}>
                {device.label}
              </option>
            ))}
          </select>
        )}
        {outputMessage && <small className="studio-monitor-output-message">{outputMessage}</small>}
      </div>
    </div>
  );
}
