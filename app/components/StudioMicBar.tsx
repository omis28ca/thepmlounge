"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { WhipPublisher } from "../lib/whip-publisher";
import { StudioMonitor } from "./StudioMonitor";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "/api";
const HEARTBEAT_MILLISECONDS = 3_000;
const MIC_RECONNECT_DELAYS = [1_500, 3_000, 5_000, 10_000];

type StudioConfig = {
  preferred_mic_device_id: string | null;
  preferred_mic_label: string | null;
  mic_hotkey: string;
  mic_live: boolean;
  session_active: boolean;
};

type StudioSession = {
  session_id: string;
  publish_token: string;
  whip_url: string;
  expires_at: string;
};

type MicStatus =
  | "loading"
  | "connecting"
  | "reconnecting"
  | "ready"
  | "live"
  | "permission"
  | "policy"
  | "error"
  | "unsupported";

type StudioMicBarProps = {
  nowTitle: string;
  nowArtist: string;
  nextTitle: string;
};

async function studioRequest(path: string, init?: RequestInit) {
  const headers = new Headers(init?.headers);
  if (init?.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const method = (init?.method ?? "GET").toUpperCase();
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
    headers.set("X-ZBM-CSRF", "1");
  }
  const response = await fetch(`${API_URL}${path}`, {
    ...init,
    headers,
    cache: "no-store",
  });
  if (!response.ok) {
    let message = "The Studio could not complete that request.";
    try {
      const payload = (await response.json()) as { detail?: string };
      if (payload.detail) message = payload.detail;
    } catch {
      // Keep the plain-language fallback.
    }
    throw new Error(message);
  }
  return response;
}

function inputDevices(devices: MediaDeviceInfo[]) {
  return devices.filter((device) => device.kind === "audioinput");
}

function isInteractiveTarget(target: EventTarget | null) {
  return (
    target instanceof HTMLElement &&
    (target.isContentEditable ||
      ["BUTTON", "INPUT", "SELECT", "TEXTAREA"].includes(target.tagName))
  );
}

type BrowserPermissionsPolicy = {
  allowsFeature: (feature: string) => boolean;
};

function serverAllowsMicrophone() {
  const policyDocument = document as Document & {
    permissionsPolicy?: BrowserPermissionsPolicy;
    featurePolicy?: BrowserPermissionsPolicy;
  };
  const policy = policyDocument.permissionsPolicy ?? policyDocument.featurePolicy;
  return policy ? policy.allowsFeature("microphone") : null;
}

async function microphonePermissionState() {
  if (!navigator.permissions?.query) return null;
  try {
    const permission = await navigator.permissions.query({
      name: "microphone" as PermissionName,
    });
    return permission.state;
  } catch {
    // Safari and older browsers can use getUserMedia without exposing this query.
    return null;
  }
}

function canonicalHotkey(event: KeyboardEvent) {
  if (["Control", "Alt", "Shift", "Meta"].includes(event.key)) return null;
  const parts: string[] = [];
  if (event.ctrlKey) parts.push("Control");
  if (event.altKey) parts.push("Alt");
  if (event.shiftKey) parts.push("Shift");
  if (event.metaKey) parts.push("Meta");
  parts.push(event.code);
  return parts.join("+");
}

function hotkeyLabel(value: string) {
  return value
    .replace("Control", "Ctrl")
    .replace("Key", "")
    .replace("Digit", "")
    .replace("Arrow", "");
}

function microphoneError(error: unknown) {
  if (error instanceof DOMException) {
    if (error.name === "NotAllowedError" || error.name === "SecurityError") {
      return "Chrome blocked the microphone. Open the site controls beside the address, set Microphone to Allow, then try again.";
    }
    if (error.name === "NotFoundError" || error.name === "OverconstrainedError") {
      return "The preferred microphone is not connected.";
    }
  }
  return error instanceof Error
    ? error.message
    : "The microphone could not be prepared.";
}

export function StudioMicBar({
  nowTitle,
  nowArtist,
  nextTitle,
}: StudioMicBarProps) {
  const [config, setConfig] = useState<StudioConfig>({
    preferred_mic_device_id: null,
    preferred_mic_label: null,
    mic_hotkey: "Control+Shift+KeyM",
    mic_live: false,
    session_active: false,
  });
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [selectedDeviceId, setSelectedDeviceId] = useState("");
  const [activeDeviceLabel, setActiveDeviceLabel] = useState("Microphone");
  const [status, setStatus] = useState<MicStatus>("loading");
  const [message, setMessage] = useState("Preparing the Studio microphone…");
  const [level, setLevel] = useState(0);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [settingsError, setSettingsError] = useState("");
  const [recordingHotkey, setRecordingHotkey] = useState(false);
  const [draftHotkey, setDraftHotkey] = useState("Control+Shift+KeyM");
  const [micOnAir, setMicOnAir] = useState(false);

  const streamRef = useRef<MediaStream | null>(null);
  const publisherRef = useRef<WhipPublisher | null>(null);
  const sessionIdRef = useRef<string | null>(null);
  const heartbeatRef = useRef<number | null>(null);
  const meterFrameRef = useRef<number | null>(null);
  const meterContextRef = useRef<AudioContext | null>(null);
  const mountedRef = useRef(true);
  const activeDeviceIdRef = useRef("");
  const connectSequenceRef = useRef(0);
  const toggleBusyRef = useRef(false);
  const reconnectTimerRef = useRef<number | null>(null);
  const reconnectAttemptRef = useRef(0);
  const desiredPreparedRef = useRef(false);
  const desiredLiveRef = useRef(false);
  const connectMicrophoneRef = useRef<
    (
      requestedDeviceId: string,
      allowFallback: boolean,
      options?: { recovering?: boolean; restoreLive?: boolean },
    ) => Promise<void>
  >(async () => {});
  const connectPublisherRef = useRef<
    (
      stream: MediaStream,
      sequence: number,
      label: string,
      usedFallback: boolean,
      recovering: boolean,
      restoreLive: boolean,
    ) => Promise<void>
  >(async () => {});

  const refreshDevices = useCallback(async () => {
    if (!navigator.mediaDevices?.enumerateDevices) return [];
    const available = inputDevices(await navigator.mediaDevices.enumerateDevices());
    if (mountedRef.current) setDevices(available);
    return available;
  }, []);

  const clearReconnect = useCallback(() => {
    if (reconnectTimerRef.current !== null) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
  }, []);

  const stopNetworkResources = useCallback(() => {
    if (heartbeatRef.current !== null) {
      window.clearInterval(heartbeatRef.current);
      heartbeatRef.current = null;
    }
    const publisher = publisherRef.current;
    publisherRef.current = null;
    void publisher?.close();
  }, []);

  const stopLocalResources = useCallback(() => {
    connectSequenceRef.current += 1;
    clearReconnect();
    stopNetworkResources();
    if (meterFrameRef.current !== null) {
      window.cancelAnimationFrame(meterFrameRef.current);
      meterFrameRef.current = null;
    }
    void meterContextRef.current?.close();
    meterContextRef.current = null;
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    activeDeviceIdRef.current = "";
    if (mountedRef.current) setLevel(0);
  }, [clearReconnect, stopNetworkResources]);

  const closeBackendSession = useCallback(async (sessionId: string | null) => {
    if (!sessionId) return;
    try {
      await studioRequest("/admin/studio/mic-live", {
        method: "PUT",
        body: JSON.stringify({ session_id: sessionId, live: false }),
        keepalive: true,
      });
    } catch {
      // The heartbeat lease still restores music if this request cannot arrive.
    }
    try {
      await studioRequest(`/admin/studio/session/${sessionId}`, {
        method: "DELETE",
        keepalive: true,
      });
    } catch {
      // A replaced or expired session is already safe.
    }
  }, []);

  const failMicrophone = useCallback(
    (failure: string) => {
      desiredPreparedRef.current = false;
      desiredLiveRef.current = false;
      reconnectAttemptRef.current = 0;
      const sessionId = sessionIdRef.current;
      sessionIdRef.current = null;
      stopLocalResources();
      void closeBackendSession(sessionId);
      if (mountedRef.current) {
        setMicOnAir(false);
        setStatus("error");
        setMessage(failure);
      }
    },
    [closeBackendSession, stopLocalResources],
  );

  const scheduleMicrophoneReconnect = useCallback(
    (failure: string, reacquireMicrophone = false) => {
      if (!desiredPreparedRef.current || !mountedRef.current) return;
      clearReconnect();
      const sequence = connectSequenceRef.current;
      const restoreLive = desiredLiveRef.current;
      const requestedDeviceId = activeDeviceIdRef.current;
      const label = activeDeviceLabel;
      const sessionId = sessionIdRef.current;
      sessionIdRef.current = null;
      stopNetworkResources();
      void closeBackendSession(sessionId);
      setMicOnAir(false);
      setStatus("reconnecting");
      setMessage(
        `${failure} Music is at full volume while the Studio reconnects automatically.`,
      );

      const attempt = reconnectAttemptRef.current;
      const delay =
        MIC_RECONNECT_DELAYS[Math.min(attempt, MIC_RECONNECT_DELAYS.length - 1)];
      reconnectAttemptRef.current += 1;
      reconnectTimerRef.current = window.setTimeout(() => {
        reconnectTimerRef.current = null;
        if (
          !mountedRef.current ||
          !desiredPreparedRef.current ||
          sequence !== connectSequenceRef.current
        ) {
          return;
        }
        const currentStream = streamRef.current;
        const streamEnded =
          !currentStream ||
          currentStream.getAudioTracks().every((track) => track.readyState === "ended");
        if (reacquireMicrophone || streamEnded) {
          void connectMicrophoneRef.current(requestedDeviceId, true, {
            recovering: true,
            restoreLive,
          });
        } else {
          void connectPublisherRef.current(
            currentStream,
            sequence,
            label,
            false,
            true,
            restoreLive,
          );
        }
      }, delay);
    },
    [
      activeDeviceLabel,
      clearReconnect,
      closeBackendSession,
      stopNetworkResources,
    ],
  );

  const startMeter = useCallback((stream: MediaStream) => {
    const AudioContextClass = window.AudioContext;
    if (!AudioContextClass) return;
    const context = new AudioContextClass();
    const analyser = context.createAnalyser();
    analyser.fftSize = 512;
    analyser.smoothingTimeConstant = 0.75;
    context.createMediaStreamSource(stream).connect(analyser);
    meterContextRef.current = context;
    const samples = new Uint8Array(analyser.fftSize);
    const update = () => {
      analyser.getByteTimeDomainData(samples);
      let sum = 0;
      for (const sample of samples) {
        const centered = (sample - 128) / 128;
        sum += centered * centered;
      }
      const rms = Math.sqrt(sum / samples.length);
      if (mountedRef.current) setLevel(Math.min(100, Math.round(rms * 360)));
      meterFrameRef.current = window.requestAnimationFrame(update);
    };
    update();
  }, []);

  const connectPublisher = useCallback(
    async (
      stream: MediaStream,
      sequence: number,
      label: string,
      usedFallback: boolean,
      recovering: boolean,
      restoreLive: boolean,
    ) => {
      try {
        if (recovering) {
          setStatus("reconnecting");
          setMessage("Reconnecting the microphone to the station…");
        }
        const response = await studioRequest("/admin/studio/session", {
          method: "POST",
        });
        const studioSession = (await response.json()) as StudioSession;
        if (!mountedRef.current || sequence !== connectSequenceRef.current) {
          void closeBackendSession(studioSession.session_id);
          return;
        }
        sessionIdRef.current = studioSession.session_id;
        const publisher = new WhipPublisher({
          url: studioSession.whip_url,
          token: studioSession.publish_token,
          stream,
          onDisconnected: (message) => scheduleMicrophoneReconnect(message),
        });
        publisherRef.current = publisher;
        await publisher.connect();
        if (!mountedRef.current || sequence !== connectSequenceRef.current) {
          void publisher.close();
          return;
        }

        let heartbeatFailures = 0;
        let heartbeatInFlight = false;
        const heartbeat = async () => {
          if (heartbeatInFlight) return;
          const sessionId = sessionIdRef.current;
          if (!sessionId) return;
          heartbeatInFlight = true;
          try {
            await studioRequest("/admin/studio/session/heartbeat", {
              method: "POST",
              body: JSON.stringify({ session_id: sessionId }),
            });
            heartbeatFailures = 0;
          } catch {
            heartbeatFailures += 1;
            if (heartbeatFailures >= 3) {
              scheduleMicrophoneReconnect("The Studio lost contact with the station.");
            }
          } finally {
            heartbeatInFlight = false;
          }
        };
        await heartbeat();
        if (!mountedRef.current || sequence !== connectSequenceRef.current) return;
        heartbeatRef.current = window.setInterval(
          () => void heartbeat(),
          HEARTBEAT_MILLISECONDS,
        );

        if (restoreLive) {
          const liveResponse = await studioRequest("/admin/studio/mic-live", {
            method: "PUT",
            body: JSON.stringify({
              session_id: studioSession.session_id,
              live: true,
            }),
          });
          const result = (await liveResponse.json()) as { live: boolean };
          desiredLiveRef.current = result.live;
          reconnectAttemptRef.current = 0;
          setMicOnAir(result.live);
          setStatus(result.live ? "live" : "ready");
          setMessage(
            result.live
              ? `${label} reconnected. Your voice is back on air and music is softer.`
              : `${label} reconnected and is ready.`,
          );
          return;
        }

        desiredLiveRef.current = false;
        reconnectAttemptRef.current = 0;
        setMicOnAir(false);
        setStatus("ready");
        setMessage(
          recovering
            ? `${label} reconnected and is ready.`
            : usedFallback
              ? `Preferred microphone unavailable. Using ${label}.`
              : `${label} is ready.`,
        );
      } catch (error) {
        if (!mountedRef.current || sequence !== connectSequenceRef.current) return;
        if (desiredPreparedRef.current) {
          scheduleMicrophoneReconnect(microphoneError(error));
        } else {
          failMicrophone(microphoneError(error));
        }
      }
    },
    [closeBackendSession, failMicrophone, scheduleMicrophoneReconnect],
  );

  useEffect(() => {
    connectPublisherRef.current = connectPublisher;
  }, [connectPublisher]);

  const connectMicrophone = useCallback(
    async (
      requestedDeviceId: string,
      allowFallback: boolean,
      options: { recovering?: boolean; restoreLive?: boolean } = {},
    ) => {
      const recovering = options.recovering ?? false;
      const restoreLive = options.restoreLive ?? desiredLiveRef.current;
      if (!window.isSecureContext) {
        desiredPreparedRef.current = false;
        desiredLiveRef.current = false;
        setStatus("unsupported");
        setMessage("Microphone access requires the Studio to use a secure HTTPS address.");
        return;
      }
      if (serverAllowsMicrophone() === false) {
        desiredPreparedRef.current = false;
        desiredLiveRef.current = false;
        setStatus("policy");
        setMessage(
          "The station server is blocking microphone access. Ask the station administrator to reload its web configuration.",
        );
        return;
      }
      if (!navigator.mediaDevices?.getUserMedia) {
        desiredPreparedRef.current = false;
        desiredLiveRef.current = false;
        setStatus("unsupported");
        setMessage("Use a current Chrome, Edge, Firefox, or Safari browser.");
        return;
      }
      const previousSession = sessionIdRef.current;
      sessionIdRef.current = null;
      if (!recovering) {
        desiredPreparedRef.current = false;
        desiredLiveRef.current = false;
        reconnectAttemptRef.current = 0;
      }
      stopLocalResources();
      const sequence = connectSequenceRef.current + 1;
      connectSequenceRef.current = sequence;
      void closeBackendSession(previousSession);
      setStatus(recovering ? "reconnecting" : "connecting");
      setMessage(
        recovering
          ? "Restoring the microphone automatically…"
          : "Waiting for microphone permission…",
      );
      setSettingsError("");

      let stream: MediaStream;
      let usedFallback = false;
      const baseAudio: MediaTrackConstraints = {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: false,
      };
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: requestedDeviceId
            ? { ...baseAudio, deviceId: { exact: requestedDeviceId } }
            : baseAudio,
        });
      } catch (error) {
        if (
          requestedDeviceId &&
          allowFallback &&
          error instanceof DOMException &&
          ["NotFoundError", "OverconstrainedError"].includes(error.name)
        ) {
          try {
            stream = await navigator.mediaDevices.getUserMedia({ audio: baseAudio });
            usedFallback = true;
          } catch (fallbackError) {
            if (recovering) {
              desiredPreparedRef.current = true;
              activeDeviceIdRef.current = requestedDeviceId;
              scheduleMicrophoneReconnect(microphoneError(fallbackError), true);
            } else {
              failMicrophone(microphoneError(fallbackError));
            }
            return;
          }
        } else {
          const denied =
            error instanceof DOMException &&
            ["NotAllowedError", "SecurityError"].includes(error.name);
          if (recovering && !denied) {
            desiredPreparedRef.current = true;
            activeDeviceIdRef.current = requestedDeviceId;
            scheduleMicrophoneReconnect(microphoneError(error), true);
          } else if (mountedRef.current) {
            desiredPreparedRef.current = false;
            desiredLiveRef.current = false;
            setStatus(denied ? "permission" : "error");
            setMessage(microphoneError(error));
          }
          return;
        }
      }

      if (!mountedRef.current || sequence !== connectSequenceRef.current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      streamRef.current = stream;
      desiredPreparedRef.current = true;
      setMessage("Microphone allowed. Connecting to the station…");
      const track = stream.getAudioTracks()[0];
      const actualDeviceId = track.getSettings().deviceId ?? "";
      activeDeviceIdRef.current = actualDeviceId;
      setSelectedDeviceId(actualDeviceId);
      track.addEventListener(
        "ended",
        () =>
          scheduleMicrophoneReconnect(
            "The selected microphone was disconnected.",
            true,
          ),
        { once: true },
      );

      try {
        const available = await refreshDevices();
        const actualDevice = available.find((device) => device.deviceId === actualDeviceId);
        const label = actualDevice?.label || track.label || "Microphone";
        setActiveDeviceLabel(label);
        startMeter(stream);
        await connectPublisher(
          stream,
          sequence,
          label,
          usedFallback,
          recovering,
          restoreLive,
        );
      } catch (error) {
        if (recovering && desiredPreparedRef.current) {
          scheduleMicrophoneReconnect(microphoneError(error), true);
        } else {
          failMicrophone(microphoneError(error));
        }
      }
    },
    [
      closeBackendSession,
      connectPublisher,
      failMicrophone,
      refreshDevices,
      scheduleMicrophoneReconnect,
      startMeter,
      stopLocalResources,
    ],
  );

  useEffect(() => {
    connectMicrophoneRef.current = connectMicrophone;
  }, [connectMicrophone]);

  const playCue = useCallback((goingLive: boolean) => {
    try {
      const context = new AudioContext();
      const oscillator = context.createOscillator();
      const gain = context.createGain();
      oscillator.frequency.value = goingLive ? 880 : 520;
      gain.gain.setValueAtTime(0.0001, context.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.07, context.currentTime + 0.015);
      gain.gain.exponentialRampToValueAtTime(0.0001, context.currentTime + 0.12);
      oscillator.connect(gain).connect(context.destination);
      oscillator.start();
      oscillator.stop(context.currentTime + 0.13);
      oscillator.addEventListener("ended", () => void context.close(), { once: true });
    } catch {
      // The red/green state is always the primary confirmation.
    }
  }, []);

  const toggleMic = useCallback(async () => {
    if (toggleBusyRef.current) return;
    toggleBusyRef.current = true;
    const sessionId = sessionIdRef.current;
    if (!sessionId || !["ready", "live"].includes(status)) {
      try {
        await connectMicrophone(
          config.preferred_mic_device_id ?? selectedDeviceId,
          true,
        );
      } finally {
        toggleBusyRef.current = false;
      }
      return;
    }
    const goingLive = status !== "live";
    desiredLiveRef.current = goingLive;
    setStatus("connecting");
    setMessage(goingLive ? "Opening the microphone…" : "Returning to music…");
    try {
      const response = await studioRequest("/admin/studio/mic-live", {
        method: "PUT",
        body: JSON.stringify({ session_id: sessionId, live: goingLive }),
      });
      const result = (await response.json()) as { live: boolean };
      desiredLiveRef.current = result.live;
      setMicOnAir(result.live);
      setStatus(result.live ? "live" : "ready");
      setMessage(
        result.live
          ? "Your voice is on air. Music is softer."
          : `${activeDeviceLabel} is ready. Music is back at full volume.`,
      );
      playCue(result.live);
    } catch (error) {
      scheduleMicrophoneReconnect(microphoneError(error));
    } finally {
      toggleBusyRef.current = false;
    }
  }, [
    activeDeviceLabel,
    config.preferred_mic_device_id,
    connectMicrophone,
    playCue,
    scheduleMicrophoneReconnect,
    selectedDeviceId,
    status,
  ]);

  useEffect(() => {
    mountedRef.current = true;
    const initialize = async () => {
      try {
        const response = await studioRequest("/admin/studio/config");
        const loaded = (await response.json()) as StudioConfig;
        if (!mountedRef.current) return;
        setConfig(loaded);
        desiredPreparedRef.current = false;
        desiredLiveRef.current = false;
        setMicOnAir(false);
        setDraftHotkey(loaded.mic_hotkey);
        setSelectedDeviceId(loaded.preferred_mic_device_id ?? "");
        await refreshDevices();

        if (!window.isSecureContext) {
          setStatus("unsupported");
          setMessage("Microphone access requires the Studio to use a secure HTTPS address.");
          return;
        }
        if (serverAllowsMicrophone() === false) {
          setStatus("policy");
          setMessage(
            "The station server is blocking microphone access. Ask the station administrator to reload its web configuration.",
          );
          return;
        }
        if (!navigator.mediaDevices?.getUserMedia) {
          setStatus("unsupported");
          setMessage("Use a current Chrome, Edge, Firefox, or Safari browser.");
          return;
        }

        const permission = await microphonePermissionState();
        if (permission === "granted") {
          await connectMicrophone(loaded.preferred_mic_device_id ?? "", true);
        } else {
          desiredPreparedRef.current = false;
          setStatus("permission");
          setMessage(
            permission === "denied"
              ? "Chrome has blocked this site's microphone. Change it to Allow in site controls."
              : "Click Prepare microphone. Chrome will ask for permission, then the microphone list will appear.",
          );
        }
      } catch (error) {
        if (mountedRef.current) {
          setStatus("error");
          setMessage(microphoneError(error));
        }
      }
    };
    void initialize();
    return () => {
      mountedRef.current = false;
      desiredPreparedRef.current = false;
      desiredLiveRef.current = false;
      const sessionId = sessionIdRef.current;
      sessionIdRef.current = null;
      stopLocalResources();
      void closeBackendSession(sessionId);
    };
  }, [closeBackendSession, connectMicrophone, refreshDevices, stopLocalResources]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.repeat || event.isComposing) return;
      const hotkey = canonicalHotkey(event);
      if (!hotkey) return;
      if (recordingHotkey) {
        event.preventDefault();
        event.stopPropagation();
        setDraftHotkey(hotkey);
        setRecordingHotkey(false);
        return;
      }
      if (isInteractiveTarget(event.target)) return;
      if (hotkey === config.mic_hotkey) {
        event.preventDefault();
        event.stopPropagation();
        void toggleMic();
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [config.mic_hotkey, recordingHotkey, toggleMic]);

  useEffect(() => {
    if (!navigator.mediaDevices?.addEventListener) return;
    const onDeviceChange = async () => {
      const available = await refreshDevices();
      const preferredId = config.preferred_mic_device_id;
      if (
        preferredId &&
        status !== "live" &&
        activeDeviceIdRef.current !== preferredId &&
        available.some((device) => device.deviceId === preferredId)
      ) {
        void connectMicrophone(preferredId, false);
      }
    };
    navigator.mediaDevices.addEventListener("devicechange", onDeviceChange);
    return () =>
      navigator.mediaDevices.removeEventListener("devicechange", onDeviceChange);
  }, [config.preferred_mic_device_id, connectMicrophone, refreshDevices, status]);

  const saveSettings = useCallback(async () => {
    setSaving(true);
    setSettingsError("");
    const selected = devices.find((device) => device.deviceId === selectedDeviceId);
    const selectedLabel =
      selected?.label ||
      (selectedDeviceId === config.preferred_mic_device_id
        ? config.preferred_mic_label
        : null);
    try {
      const response = await studioRequest("/admin/studio/config", {
        method: "PUT",
        body: JSON.stringify({
          preferred_mic_device_id: selectedDeviceId || null,
          preferred_mic_label: selectedLabel,
          mic_hotkey: draftHotkey,
        }),
      });
      const saved = (await response.json()) as StudioConfig;
      setConfig(saved);
      setSettingsOpen(false);
      setMessage("Microphone settings saved.");
      if (
        status !== "live" &&
        selectedDeviceId &&
        selectedDeviceId !== activeDeviceIdRef.current
      ) {
        await connectMicrophone(selectedDeviceId, false);
      }
    } catch (error) {
      setSettingsError(microphoneError(error));
    } finally {
      setSaving(false);
    }
  }, [config, connectMicrophone, devices, draftHotkey, selectedDeviceId, status]);

  const selectableDevices = useMemo(
    () => devices.filter((device) => device.deviceId && device.label),
    [devices],
  );

  const statusCopy = useMemo(() => {
    if (status === "live") return "MIC LIVE";
    if (status === "ready") return "MIC READY";
    if (status === "reconnecting") return "MIC RECONNECTING";
    if (status === "connecting" || status === "loading") return "CONNECTING";
    if (status === "policy") return "SERVER BLOCKED";
    if (status === "unsupported") return "NOT SUPPORTED";
    return "MIC NEEDS ATTENTION";
  }, [status]);
  const canToggle = ["ready", "live", "permission", "error"].includes(status);

  return (
    <section
      className={`studio-mic-bar ${status === "live" ? "mic-is-live" : ""} ${status === "policy" ? "mic-policy-blocked" : ""}`}
    >
      <div className="studio-mic-program">
        <span className="studio-mic-kicker">Browser Live Studio</span>
        <div className="studio-program-line">
          <span>
            <small>Now</small>
            <strong>{nowTitle}</strong>
            <em>{nowArtist}</em>
          </span>
          <span>
            <small>Next</small>
            <strong>{nextTitle}</strong>
          </span>
        </div>
      </div>

      <div className="studio-mic-state" aria-live="polite">
        <span className="studio-mic-status">
          <i aria-hidden="true" />
          {statusCopy}
        </span>
        <span className="studio-mic-device" title={message}>
          {message}
        </span>
        <span className="studio-mic-meter" aria-label={`Microphone level ${level}%`}>
          <i style={{ width: `${level}%` }} />
        </span>
      </div>

      <div className="studio-mic-actions">
        <button
          className="studio-mic-toggle"
          type="button"
          disabled={!canToggle}
          onClick={() => void toggleMic()}
          aria-pressed={status === "live"}
        >
          <span aria-hidden="true">●</span>
          {status === "live"
            ? "End microphone"
            : status === "ready"
              ? "Start microphone"
              : status === "policy"
                ? "Microphone blocked"
              : "Prepare microphone"}
        </button>
        <kbd>{hotkeyLabel(config.mic_hotkey)}</kbd>
        <button
          className="studio-mic-settings-button"
          type="button"
          onClick={() => {
            setSettingsError("");
            setSettingsOpen((open) => !open);
            void refreshDevices();
          }}
          aria-expanded={settingsOpen}
        >
          Microphone settings
        </button>
      </div>

      <StudioMonitor micLive={micOnAir} />

      {settingsOpen && (
        <div className="studio-mic-settings">
          <div>
            <span className="studio-mic-kicker">Microphone settings</span>
            <h2>Remember the DJ&apos;s microphone</h2>
            <p>
              The Studio selects this microphone automatically whenever it is connected.
            </p>
          </div>
          <label>
            Preferred microphone
            <select
              value={selectedDeviceId}
              onChange={(event) => setSelectedDeviceId(event.target.value)}
              disabled={status === "live"}
            >
              <option value="">System default</option>
              {config.preferred_mic_device_id &&
                !devices.some(
                  (device) => device.deviceId === config.preferred_mic_device_id,
                ) && (
                  <option value={config.preferred_mic_device_id} disabled>
                    {config.preferred_mic_label || "Preferred microphone"} — unavailable
                  </option>
                )}
              {selectableDevices.map((device, index) => (
                <option key={device.deviceId || `device-${index}`} value={device.deviceId}>
                  {device.label || `Microphone ${index + 1}`}
                </option>
              ))}
            </select>
          </label>
          <label>
            Microphone toggle shortcut
            <span className="studio-hotkey-picker">
              <kbd>{hotkeyLabel(draftHotkey)}</kbd>
              <button
                type="button"
                onClick={() => setRecordingHotkey(true)}
                className={recordingHotkey ? "recording" : ""}
              >
                {recordingHotkey ? "Press the new shortcut…" : "Change shortcut"}
              </button>
            </span>
          </label>
          <div className="studio-mic-settings-actions">
            <button type="button" onClick={() => setSettingsOpen(false)}>
              Cancel
            </button>
            <button
              className="save-studio-settings"
              type="button"
              disabled={saving || status === "live"}
              onClick={() => void saveSettings()}
            >
              {saving ? "Saving…" : "Save settings"}
            </button>
          </div>
          {status === "permission" && (
            <div className="studio-mic-permission-help">
              <div>
                <strong>Allow the Studio to see your microphones</strong>
                <span>
                  Chrome shows only System default until microphone permission is allowed.
                </span>
              </div>
              <button
                type="button"
                onClick={() =>
                  void connectMicrophone(
                    config.preferred_mic_device_id ?? selectedDeviceId,
                    true,
                  )
                }
              >
                Allow microphone access
              </button>
            </div>
          )}
          {status === "policy" && (
            <div className="studio-mic-permission-help server-policy" role="alert">
              <div>
                <strong>Station setup is blocking the microphone</strong>
                <span>
                  Ask the person managing the station to reload its web configuration,
                  then refresh this page.
                </span>
              </div>
            </div>
          )}
          {settingsError && (
            <p className="studio-mic-settings-error" role="alert">
              {settingsError}
            </p>
          )}
        </div>
      )}
    </section>
  );
}
