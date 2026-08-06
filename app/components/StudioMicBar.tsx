"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { PushToTalkLatch, stopMediaTracks } from "../lib/push-to-talk";
import { WhipPublisher } from "../lib/whip-publisher";
import { StudioMonitor } from "./StudioMonitor";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "/api";
const HEARTBEAT_MILLISECONDS = 3_000;
const CLEANUP_TIMEOUT_MILLISECONDS = 1_500;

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
  turn: { urls: string[]; username: string; credential: string };
};

type MicStatus =
  | "loading"
  | "idle"
  | "connecting"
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

type HoldSource =
  | { kind: "keyboard"; triggerCode: string }
  | { kind: "pointer"; pointerId: number };

type StopOptions = {
  source?: HoldSource;
  force?: boolean;
  status?: MicStatus;
  message?: string;
};

type ActivationResult = { live: boolean };

async function studioRequest(path: string, init?: RequestInit) {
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

function isTextEntryTarget(target: EventTarget | null) {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable || ["SELECT", "TEXTAREA"].includes(target.tagName)) {
    return true;
  }
  if (!(target instanceof HTMLInputElement)) return false;
  return ![
    "button",
    "checkbox",
    "color",
    "file",
    "radio",
    "range",
    "reset",
    "submit",
  ].includes(target.type);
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

function releasedRequiredModifier(event: KeyboardEvent, value: string) {
  return (
    (event.key === "Control" && value.includes("Control+")) ||
    (event.key === "Alt" && value.includes("Alt+")) ||
    (event.key === "Shift" && value.includes("Shift+")) ||
    (event.key === "Meta" && value.includes("Meta+"))
  );
}

function sameHoldSource(left: HoldSource | null, right: HoldSource) {
  if (!left || left.kind !== right.kind) return false;
  return left.kind === "keyboard"
    ? left.triggerCode === (right as Extract<HoldSource, { kind: "keyboard" }>).triggerCode
    : left.pointerId === (right as Extract<HoldSource, { kind: "pointer" }>).pointerId;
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
    : "The microphone could not be started.";
}

function permissionFailure(error: unknown) {
  return (
    error instanceof DOMException &&
    ["NotAllowedError", "SecurityError"].includes(error.name)
  );
}

function audioConstraints(deviceId: string): MediaTrackConstraints {
  const base: MediaTrackConstraints = {
    channelCount: 1,
    echoCancellation: true,
    noiseSuppression: true,
    autoGainControl: false,
  };
  return deviceId ? { ...base, deviceId: { exact: deviceId } } : base;
}

async function settleWithin(promise: Promise<unknown> | null, timeoutMs: number) {
  if (!promise) return;
  let timeout: number | null = null;
  try {
    await Promise.race([
      promise.catch(() => undefined),
      new Promise<void>((resolve) => {
        timeout = window.setTimeout(resolve, timeoutMs);
      }),
    ]);
  } finally {
    if (timeout !== null) window.clearTimeout(timeout);
  }
}

type TimedResult<T> =
  | { status: "fulfilled"; value: T }
  | { status: "rejected" | "timed-out" };

async function resultWithin<T>(
  promise: Promise<T>,
  timeoutMs: number,
): Promise<TimedResult<T>> {
  let timeout: number | null = null;
  try {
    return await Promise.race([
      promise.then<TimedResult<T>, TimedResult<T>>(
        (value) => ({ status: "fulfilled", value }),
        () => ({ status: "rejected" }),
      ),
      new Promise<TimedResult<T>>((resolve) => {
        timeout = window.setTimeout(
          () => resolve({ status: "timed-out" }),
          timeoutMs,
        );
      }),
    ]);
  } finally {
    if (timeout !== null) window.clearTimeout(timeout);
  }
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
  const [status, setStatus] = useState<MicStatus>("loading");
  const [message, setMessage] = useState("Loading microphone settings…");
  const [level, setLevel] = useState(0);
  const [holdingToTalk, setHoldingToTalk] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [settingsError, setSettingsError] = useState("");
  const [recordingHotkey, setRecordingHotkey] = useState(false);
  const [draftHotkey, setDraftHotkey] = useState("Control+Shift+KeyM");
  const [micOnAir, setMicOnAir] = useState(false);
  const [requestingPermission, setRequestingPermission] = useState(false);

  const streamRef = useRef<MediaStream | null>(null);
  const publisherRef = useRef<WhipPublisher | null>(null);
  const sessionIdRef = useRef<string | null>(null);
  const sessionCreationRef = useRef<Promise<StudioSession> | null>(null);
  const heartbeatRef = useRef<number | null>(null);
  const meterFrameRef = useRef<number | null>(null);
  const meterContextRef = useRef<AudioContext | null>(null);
  const mountedRef = useRef(true);
  const permissionProbeRef = useRef(false);
  const connectSequenceRef = useRef(0);
  const activationRef = useRef<Promise<void> | null>(null);
  const teardownRef = useRef<Promise<void>>(Promise.resolve());
  const holdLatchRef = useRef(new PushToTalkLatch());
  const holdSourceRef = useRef<HoldSource | null>(null);
  const startPushToTalkRef = useRef<(generation: number) => Promise<void>>(
    async () => {},
  );
  const stopPushToTalkRef = useRef<(options?: StopOptions) => void>(() => {});

  const refreshDevices = useCallback(async () => {
    if (!navigator.mediaDevices?.enumerateDevices) return [];
    const available = inputDevices(await navigator.mediaDevices.enumerateDevices());
    if (mountedRef.current) setDevices(available);
    return available;
  }, []);

  const setBackendMicLive = useCallback(async (sessionId: string, live: boolean) => {
    const response = await studioRequest("/admin/studio/mic-live", {
      method: "PUT",
      body: JSON.stringify({ session_id: sessionId, live }),
      keepalive: !live,
    });
    return (await response.json()) as ActivationResult;
  }, []);

  const deleteBackendSession = useCallback(async (sessionId: string) => {
    await studioRequest(`/admin/studio/session/${sessionId}`, {
      method: "DELETE",
      keepalive: true,
    });
  }, []);

  const stopLocalResources = useCallback(() => {
    connectSequenceRef.current += 1;
    if (heartbeatRef.current !== null) {
      window.clearInterval(heartbeatRef.current);
      heartbeatRef.current = null;
    }
    const publisher = publisherRef.current;
    publisherRef.current = null;
    const publisherClose = publisher?.close() ?? Promise.resolve();
    if (meterFrameRef.current !== null) {
      window.cancelAnimationFrame(meterFrameRef.current);
      meterFrameRef.current = null;
    }
    void meterContextRef.current?.close();
    meterContextRef.current = null;
    stopMediaTracks(streamRef.current);
    streamRef.current = null;
    if (mountedRef.current) setLevel(0);
    return publisherClose;
  }, []);

  const cleanupSession = useCallback(
    async (
      sessionId: string | null,
      sessionCreation: Promise<StudioSession> | null,
      activation: Promise<void> | null,
      publisherClose: Promise<void>,
    ) => {
      let cleanupSessionId = sessionId;
      if (!cleanupSessionId && sessionCreation) {
        const creationResult = await resultWithin(
          sessionCreation,
          CLEANUP_TIMEOUT_MILLISECONDS,
        );
        if (creationResult.status === "fulfilled") {
          cleanupSessionId = creationResult.value.session_id;
        } else if (creationResult.status === "timed-out") {
          // Do not freeze every later hold behind a stalled request. If it
          // eventually succeeds, remove that stale singleton session then.
          void sessionCreation
            .then((created) => deleteBackendSession(created.session_id))
            .catch(() => undefined);
        }
      }

      if (!cleanupSessionId) {
        await settleWithin(publisherClose, CLEANUP_TIMEOUT_MILLISECONDS);
        return;
      }

      // Restore music immediately. If `live: true` is still in flight, send a
      // second restore after it settles so activation cannot finish last.
      const immediateRestore = setBackendMicLive(cleanupSessionId, false);
      const lateRestore = activation
        ? activation.then(
            () => setBackendMicLive(cleanupSessionId, false),
            () => setBackendMicLive(cleanupSessionId, false),
          )
        : Promise.resolve();

      // Keep the publish token valid briefly so a late WHIP response can expose
      // its cleanup URL. The backend DELETE is the final authoritative fence.
      await settleWithin(
        Promise.allSettled([
          publisherClose,
          immediateRestore,
          lateRestore,
        ]).then(() => undefined),
        CLEANUP_TIMEOUT_MILLISECONDS,
      );
      await settleWithin(
        deleteBackendSession(cleanupSessionId),
        CLEANUP_TIMEOUT_MILLISECONDS,
      );
    },
    [deleteBackendSession, setBackendMicLive],
  );

  const stopPushToTalk = useCallback(
    (options: StopOptions = {}) => {
      if (
        options.source &&
        !sameHoldSource(holdSourceRef.current, options.source)
      ) {
        return;
      }
      const released = holdLatchRef.current.release();
      const hasResources = Boolean(
        streamRef.current ||
          publisherRef.current ||
          sessionIdRef.current ||
          sessionCreationRef.current,
      );
      if (!released && !options.force && !hasResources) return;

      holdSourceRef.current = null;
      if (mountedRef.current) setHoldingToTalk(false);
      if (mountedRef.current) setMicOnAir(false);

      const sessionId = sessionIdRef.current;
      sessionIdRef.current = null;
      const sessionCreation = sessionCreationRef.current;
      sessionCreationRef.current = null;
      const activation = activationRef.current;
      activationRef.current = null;
      const publisherClose = stopLocalResources();
      const cleanup = cleanupSession(
        sessionId,
        sessionCreation,
        activation,
        publisherClose,
      );
      teardownRef.current = Promise.allSettled([
        teardownRef.current,
        cleanup,
      ]).then(() => undefined);

      if (mountedRef.current) {
        setStatus(options.status ?? "idle");
        setMessage(
          options.message ??
            "Microphone off. Music is back at full volume. Hold to talk again.",
        );
      }
    },
    [cleanupSession, stopLocalResources],
  );

  useEffect(() => {
    stopPushToTalkRef.current = stopPushToTalk;
  }, [stopPushToTalk]);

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

  const acquireMicrophone = useCallback(
    async (requestedDeviceId: string, allowFallback: boolean) => {
      try {
        return {
          stream: await navigator.mediaDevices.getUserMedia({
            audio: audioConstraints(requestedDeviceId),
          }),
          usedFallback: false,
        };
      } catch (error) {
        if (
          requestedDeviceId &&
          allowFallback &&
          error instanceof DOMException &&
          ["NotFoundError", "OverconstrainedError"].includes(error.name)
        ) {
          return {
            stream: await navigator.mediaDevices.getUserMedia({
              audio: audioConstraints(""),
            }),
            usedFallback: true,
          };
        }
        throw error;
      }
    },
    [],
  );

  const startPushToTalk = useCallback(
    async (generation: number) => {
      await teardownRef.current;
      if (!mountedRef.current || !holdLatchRef.current.isHeld(generation)) return;

      if (!window.isSecureContext) {
        stopPushToTalkRef.current({
          status: "unsupported",
          message: "Microphone access requires the Studio to use a secure HTTPS address.",
        });
        return;
      }
      if (serverAllowsMicrophone() === false) {
        stopPushToTalkRef.current({
          status: "policy",
          message:
            "The station server is blocking microphone access. Ask the station administrator to reload its web configuration.",
        });
        return;
      }
      if (!navigator.mediaDevices?.getUserMedia) {
        stopPushToTalkRef.current({
          status: "unsupported",
          message: "Use a current Chrome, Edge, Firefox, or Safari browser.",
        });
        return;
      }

      const sequence = connectSequenceRef.current + 1;
      connectSequenceRef.current = sequence;
      setStatus("connecting");
      setMessage("Starting the microphone. Keep holding; music is still at full volume.");
      setSettingsError("");

      try {
        const requestedDeviceId =
          config.preferred_mic_device_id ?? selectedDeviceId;
        const { stream, usedFallback } = await acquireMicrophone(
          requestedDeviceId,
          true,
        );
        if (
          !mountedRef.current ||
          !holdLatchRef.current.isHeld(generation) ||
          sequence !== connectSequenceRef.current
        ) {
          stopMediaTracks(stream);
          return;
        }

        streamRef.current = stream;
        const track = stream.getAudioTracks()[0];
        if (!track) throw new Error("The selected microphone supplied no audio.");
        const actualDeviceId = track.getSettings().deviceId ?? "";
        setSelectedDeviceId(actualDeviceId);
        startMeter(stream);
        track.addEventListener(
          "ended",
          () => {
            if (holdLatchRef.current.isHeld(generation)) {
              stopPushToTalkRef.current({
                status: "error",
                message:
                  "The selected microphone was disconnected. Music is back at full volume.",
              });
            }
          },
          { once: true },
        );

        const available = await refreshDevices();
        if (
          !mountedRef.current ||
          !holdLatchRef.current.isHeld(generation) ||
          sequence !== connectSequenceRef.current
        ) {
          return;
        }
        const actualDevice = available.find(
          (device) => device.deviceId === actualDeviceId,
        );
        const label = actualDevice?.label || track.label || "Microphone";
        setMessage(`${label} is connecting. Keep holding to talk.`);

        const sessionCreation = (async () => {
          const sessionResponse = await studioRequest("/admin/studio/session", {
            method: "POST",
          });
          return (await sessionResponse.json()) as StudioSession;
        })();
        sessionCreationRef.current = sessionCreation;
        let studioSession: StudioSession;
        try {
          studioSession = await sessionCreation;
        } finally {
          if (sessionCreationRef.current === sessionCreation) {
            sessionCreationRef.current = null;
          }
        }
        if (
          !mountedRef.current ||
          !holdLatchRef.current.isHeld(generation) ||
          sequence !== connectSequenceRef.current
        ) {
          return;
        }

        sessionIdRef.current = studioSession.session_id;
        const publisher = new WhipPublisher({
          url: studioSession.whip_url,
          token: studioSession.publish_token,
          turn: studioSession.turn,
          stream,
          onDisconnected: (failure) => {
            if (holdLatchRef.current.isHeld(generation)) {
              stopPushToTalkRef.current({
                status: "error",
                message: `${failure} Music is back at full volume. Release and hold again to retry.`,
              });
            }
          },
        });
        publisherRef.current = publisher;
        await publisher.connect();
        if (
          !mountedRef.current ||
          !holdLatchRef.current.isHeld(generation) ||
          sequence !== connectSequenceRef.current
        ) {
          void publisher.close();
          return;
        }

        let heartbeatFailures = 0;
        let heartbeatInFlight = false;
        const heartbeat = async () => {
          if (heartbeatInFlight || !holdLatchRef.current.isHeld(generation)) return;
          heartbeatInFlight = true;
          try {
            await studioRequest("/admin/studio/session/heartbeat", {
              method: "POST",
              body: JSON.stringify({ session_id: studioSession.session_id }),
            });
            heartbeatFailures = 0;
          } catch {
            heartbeatFailures += 1;
            if (
              heartbeatFailures >= 3 &&
              holdLatchRef.current.isHeld(generation)
            ) {
              stopPushToTalkRef.current({
                status: "error",
                message:
                  "The Studio lost contact with the station. Music is back at full volume. Release and hold again to retry.",
              });
            }
          } finally {
            heartbeatInFlight = false;
          }
        };
        await heartbeat();
        if (
          !mountedRef.current ||
          !holdLatchRef.current.isHeld(generation) ||
          sequence !== connectSequenceRef.current
        ) {
          return;
        }
        heartbeatRef.current = window.setInterval(
          () => void heartbeat(),
          HEARTBEAT_MILLISECONDS,
        );

        const activation = (async () => {
          const result = await setBackendMicLive(studioSession.session_id, true);
          if (!result.live) {
            throw new Error("The station did not open the microphone.");
          }
        })();
        activationRef.current = activation;
        try {
          await activation;
        } finally {
          if (activationRef.current === activation) activationRef.current = null;
        }
        if (
          !mountedRef.current ||
          !holdLatchRef.current.isHeld(generation) ||
          sequence !== connectSequenceRef.current
        ) {
          return;
        }

        setMicOnAir(true);
        setStatus("live");
        setMessage(
          usedFallback
            ? `Preferred microphone unavailable. ${label} is on air; music is softly audible.`
            : `${label} is on air. Music is softly audible. Release to stop.`,
        );
      } catch (error) {
        if (!mountedRef.current || !holdLatchRef.current.isHeld(generation)) return;
        stopPushToTalkRef.current({
          status: permissionFailure(error) ? "permission" : "error",
          message: `${microphoneError(error)} Music remains at full volume.`,
        });
      }
    },
    [
      acquireMicrophone,
      config.preferred_mic_device_id,
      refreshDevices,
      selectedDeviceId,
      setBackendMicLive,
      startMeter,
    ],
  );

  useEffect(() => {
    startPushToTalkRef.current = startPushToTalk;
  }, [startPushToTalk]);

  const beginPushToTalk = useCallback(
    (source: HoldSource) => {
      if (permissionProbeRef.current) return;
      if (["loading", "policy", "unsupported"].includes(status)) return;
      if (holdSourceRef.current) return;
      const generation = holdLatchRef.current.press();
      if (generation === null) return;
      holdSourceRef.current = source;
      setHoldingToTalk(true);
      setStatus("connecting");
      setMessage("Starting the microphone. Keep holding to talk.");
      void startPushToTalkRef.current(generation);
    },
    [status],
  );

  const endPushToTalk = useCallback(
    (source: HoldSource) => stopPushToTalk({ source }),
    [stopPushToTalk],
  );

  const requestMicrophoneAccess = useCallback(async () => {
    if (
      !navigator.mediaDevices?.getUserMedia ||
      permissionProbeRef.current ||
      holdLatchRef.current.isHeld()
    ) {
      return;
    }
    permissionProbeRef.current = true;
    setRequestingPermission(true);
    setStatus("connecting");
    setMessage("Waiting for Chrome microphone permission…");
    setSettingsError("");
    let stream: MediaStream | null = null;
    try {
      const acquired = await acquireMicrophone(
        config.preferred_mic_device_id ?? selectedDeviceId,
        true,
      );
      stream = acquired.stream;
      if (!mountedRef.current || holdLatchRef.current.isHeld()) return;
      const track = stream.getAudioTracks()[0];
      const actualDeviceId = track?.getSettings().deviceId ?? "";
      if (actualDeviceId) setSelectedDeviceId(actualDeviceId);
      await refreshDevices();
      if (!mountedRef.current || holdLatchRef.current.isHeld()) return;
      setStatus("idle");
      setMessage(
        "Microphone permission saved. Capture is off until you hold to talk.",
      );
    } catch (error) {
      if (mountedRef.current && !holdLatchRef.current.isHeld()) {
        setStatus(permissionFailure(error) ? "permission" : "error");
        setMessage(microphoneError(error));
      }
    } finally {
      stopMediaTracks(stream);
      permissionProbeRef.current = false;
      if (mountedRef.current) {
        setRequestingPermission(false);
        setLevel(0);
      }
    }
  }, [
    acquireMicrophone,
    config.preferred_mic_device_id,
    refreshDevices,
    selectedDeviceId,
  ]);

  useEffect(() => {
    mountedRef.current = true;
    const initialize = async () => {
      try {
        const response = await studioRequest("/admin/studio/config");
        const loaded = (await response.json()) as StudioConfig;
        if (!mountedRef.current) return;
        setConfig(loaded);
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
        if (!mountedRef.current) return;
        if (permission === "denied") {
          setStatus("permission");
          setMessage(
            "Chrome has blocked this site's microphone. Change it to Allow in site controls.",
          );
          return;
        }
        setStatus("idle");
        setMessage(
          permission === "granted"
            ? "Microphone off. Hold the button or hotkey to talk."
            : "Hold to talk. Chrome will ask for microphone permission the first time.",
        );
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
      stopPushToTalkRef.current({ force: true });
    };
  }, [refreshDevices]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.isComposing) return;
      const hotkey = canonicalHotkey(event);
      if (recordingHotkey && hotkey) {
        event.preventDefault();
        event.stopPropagation();
        setDraftHotkey(hotkey);
        setRecordingHotkey(false);
        return;
      }
      if (hotkey !== config.mic_hotkey || isTextEntryTarget(event.target)) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.repeat) return;
      beginPushToTalk({ kind: "keyboard", triggerCode: event.code });
    };
    const onKeyUp = (event: KeyboardEvent) => {
      const source = holdSourceRef.current;
      if (source?.kind !== "keyboard") return;
      if (
        event.code !== source.triggerCode &&
        !releasedRequiredModifier(event, config.mic_hotkey)
      ) {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      endPushToTalk(source);
    };
    const onPointerEnd = (event: PointerEvent) => {
      const source = holdSourceRef.current;
      if (source?.kind === "pointer" && source.pointerId === event.pointerId) {
        endPushToTalk(source);
      }
    };
    const cancelHold = () => stopPushToTalkRef.current();
    const onVisibilityChange = () => {
      if (document.visibilityState === "hidden") cancelHold();
    };

    window.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("keyup", onKeyUp, true);
    window.addEventListener("pointerup", onPointerEnd, true);
    window.addEventListener("pointercancel", onPointerEnd, true);
    window.addEventListener("blur", cancelHold);
    window.addEventListener("pagehide", cancelHold);
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      window.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("keyup", onKeyUp, true);
      window.removeEventListener("pointerup", onPointerEnd, true);
      window.removeEventListener("pointercancel", onPointerEnd, true);
      window.removeEventListener("blur", cancelHold);
      window.removeEventListener("pagehide", cancelHold);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [
    beginPushToTalk,
    config.mic_hotkey,
    endPushToTalk,
    recordingHotkey,
  ]);

  useEffect(() => {
    if (!navigator.mediaDevices?.addEventListener) return;
    const onDeviceChange = () => void refreshDevices();
    navigator.mediaDevices.addEventListener("devicechange", onDeviceChange);
    return () =>
      navigator.mediaDevices.removeEventListener("devicechange", onDeviceChange);
  }, [refreshDevices]);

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
      setStatus("idle");
      setMessage("Microphone settings saved. Hold to talk when ready.");
    } catch (error) {
      setSettingsError(microphoneError(error));
    } finally {
      setSaving(false);
    }
  }, [config, devices, draftHotkey, selectedDeviceId]);

  const selectableDevices = useMemo(
    () => devices.filter((device) => device.deviceId && device.label),
    [devices],
  );

  const statusCopy = useMemo(() => {
    if (status === "live") return "MIC LIVE";
    if (status === "connecting") return "STARTING MIC";
    if (status === "idle") return "MIC OFF";
    if (status === "policy") return "SERVER BLOCKED";
    if (status === "unsupported") return "NOT SUPPORTED";
    if (status === "loading") return "LOADING";
    return "MIC NEEDS ATTENTION";
  }, [status]);
  const canPress =
    !requestingPermission &&
    !["loading", "policy", "unsupported"].includes(status);
  const settingsLocked =
    requestingPermission ||
    holdingToTalk ||
    ["connecting", "live"].includes(status);

  const beginButtonKeyboardHold = (event: React.KeyboardEvent<HTMLButtonElement>) => {
    if (!["Space", "Enter"].includes(event.code)) return;
    event.preventDefault();
    if (event.repeat) return;
    beginPushToTalk({ kind: "keyboard", triggerCode: event.code });
  };

  const endButtonKeyboardHold = (event: React.KeyboardEvent<HTMLButtonElement>) => {
    const source = holdSourceRef.current;
    if (source?.kind !== "keyboard" || source.triggerCode !== event.code) return;
    event.preventDefault();
    endPushToTalk(source);
  };

  return (
    <section
      className={`studio-mic-bar ${status === "live" ? "mic-is-live" : ""} ${holdingToTalk ? "mic-is-held" : ""} ${status === "policy" ? "mic-policy-blocked" : ""}`}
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
          disabled={!canPress}
          onPointerDown={(event) => {
            if (event.button !== 0) return;
            event.preventDefault();
            event.currentTarget.setPointerCapture(event.pointerId);
            beginPushToTalk({ kind: "pointer", pointerId: event.pointerId });
          }}
          onPointerUp={(event) => {
            const source: HoldSource = {
              kind: "pointer",
              pointerId: event.pointerId,
            };
            endPushToTalk(source);
          }}
          onPointerCancel={(event) =>
            endPushToTalk({ kind: "pointer", pointerId: event.pointerId })
          }
          onLostPointerCapture={(event) =>
            endPushToTalk({ kind: "pointer", pointerId: event.pointerId })
          }
          onKeyDown={beginButtonKeyboardHold}
          onKeyUp={endButtonKeyboardHold}
          onClick={(event) => event.preventDefault()}
          aria-pressed={holdingToTalk}
          aria-describedby="studio-push-to-talk-help"
        >
          <span aria-hidden="true">●</span>
          {status === "live"
            ? "Talking — release to stop"
            : status === "connecting"
              ? "Keep holding…"
              : status === "policy"
                ? "Microphone blocked"
                : "Hold to talk"}
        </button>
        <kbd>Hold {hotkeyLabel(config.mic_hotkey)}</kbd>
        <span className="sr-only" id="studio-push-to-talk-help">
          Hold this button or the assigned shortcut while speaking. Releasing it
          stops microphone capture and returns music to full volume.
        </span>
        <button
          className="studio-mic-settings-button"
          type="button"
          disabled={settingsLocked}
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
              The Studio selects this microphone when you hold to talk. It does
              not capture while idle.
            </p>
          </div>
          <label>
            Preferred microphone
            <select
              value={selectedDeviceId}
              onChange={(event) => setSelectedDeviceId(event.target.value)}
              disabled={settingsLocked}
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
            Push-to-talk shortcut
            <span className="studio-hotkey-picker">
              <kbd>Hold {hotkeyLabel(draftHotkey)}</kbd>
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
              disabled={saving || settingsLocked}
              onClick={() => void saveSettings()}
            >
              {saving ? "Saving…" : "Save settings"}
            </button>
          </div>
          {(status === "permission" || selectableDevices.length === 0) &&
            !["loading", "policy", "unsupported"].includes(status) && (
            <div className="studio-mic-permission-help">
              <div>
                <strong>Allow the Studio to see your microphones</strong>
                <span>
                  Permission reveals the microphone list, then capture stops until
                  you hold to talk.
                </span>
              </div>
              <button
                type="button"
                disabled={requestingPermission}
                onClick={() => void requestMicrophoneAccess()}
              >
                {requestingPermission ? "Waiting for permission…" : "Allow microphone access"}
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
