export type RtpDirection = "inbound-rtp" | "outbound-rtp";

type RtpStat = {
  type?: string;
  kind?: string;
  mediaType?: string;
  isRemote?: boolean;
  bytesReceived?: number;
  bytesSent?: number;
};

type PeerHealthOptions = {
  disconnectGraceMs?: number;
  stallMs?: number;
  pollMs?: number;
};

function peerConnected(peer: RTCPeerConnection) {
  return (
    peer.connectionState === "connected" ||
    peer.iceConnectionState === "connected" ||
    peer.iceConnectionState === "completed"
  );
}

function peerFailed(peer: RTCPeerConnection) {
  return (
    ["failed", "closed"].includes(peer.connectionState) ||
    ["failed", "closed"].includes(peer.iceConnectionState)
  );
}

export async function rtpAudioBytes(
  peer: RTCPeerConnection,
  direction: RtpDirection,
) {
  const report = await peer.getStats();
  let total = 0;
  report.forEach((rawStat) => {
    const stat = rawStat as RtpStat;
    if (stat.type !== direction || stat.isRemote) return;
    const mediaKind = stat.kind ?? stat.mediaType;
    if (mediaKind && mediaKind !== "audio") return;
    const bytes =
      direction === "inbound-rtp" ? stat.bytesReceived : stat.bytesSent;
    if (typeof bytes === "number" && Number.isFinite(bytes)) total += bytes;
  });
  return total;
}

export function waitForPeerConnected(
  peer: RTCPeerConnection,
  errorMessage: string,
  timeoutMs = 15_000,
) {
  if (peerConnected(peer)) return Promise.resolve();
  return new Promise<void>((resolve, reject) => {
    const timeout = window.setTimeout(() => {
      cleanup();
      reject(new Error(errorMessage));
    }, timeoutMs);
    const onChange = () => {
      if (peerConnected(peer)) {
        cleanup();
        resolve();
      } else if (peerFailed(peer)) {
        cleanup();
        reject(new Error(errorMessage));
      }
    };
    const cleanup = () => {
      window.clearTimeout(timeout);
      peer.removeEventListener("connectionstatechange", onChange);
      peer.removeEventListener("iceconnectionstatechange", onChange);
    };
    peer.addEventListener("connectionstatechange", onChange);
    peer.addEventListener("iceconnectionstatechange", onChange);
    onChange();
  });
}

export async function waitForRtpFlow(
  peer: RTCPeerConnection,
  direction: RtpDirection,
  errorMessage: string,
  timeoutMs = 12_000,
  pollMs = 250,
) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (peerFailed(peer)) throw new Error(errorMessage);
    try {
      if ((await rtpAudioBytes(peer, direction)) > 0) return;
    } catch {
      if (peerFailed(peer)) throw new Error(errorMessage);
    }
    await new Promise<void>((resolve) => window.setTimeout(resolve, pollMs));
  }
  throw new Error(errorMessage);
}

export function monitorPeerHealth(
  peer: RTCPeerConnection,
  direction: RtpDirection,
  onUnhealthy: () => void,
  options: PeerHealthOptions = {},
) {
  const disconnectGraceMs = options.disconnectGraceMs ?? 5_000;
  const stallMs = options.stallMs ?? 12_000;
  const pollMs = options.pollMs ?? 2_000;
  let stopped = false;
  let reported = false;
  let disconnectTimer: number | null = null;
  let pollInFlight = false;
  let lastBytes: number | null = null;
  let lastProgressAt = Date.now();

  const clearDisconnectTimer = () => {
    if (disconnectTimer !== null) {
      window.clearTimeout(disconnectTimer);
      disconnectTimer = null;
    }
  };
  const reportUnhealthy = () => {
    if (stopped || reported) return;
    reported = true;
    onUnhealthy();
  };
  const scheduleDisconnect = () => {
    if (disconnectTimer !== null || stopped) return;
    disconnectTimer = window.setTimeout(reportUnhealthy, disconnectGraceMs);
  };
  const onStateChange = () => {
    if (peerFailed(peer)) {
      clearDisconnectTimer();
      reportUnhealthy();
      return;
    }
    if (
      peer.connectionState === "disconnected" ||
      peer.iceConnectionState === "disconnected"
    ) {
      scheduleDisconnect();
      return;
    }
    if (peerConnected(peer)) clearDisconnectTimer();
  };
  const poll = async () => {
    if (pollInFlight || stopped || reported || !peerConnected(peer)) return;
    pollInFlight = true;
    try {
      const bytes = await rtpAudioBytes(peer, direction);
      if (lastBytes === null || bytes > lastBytes) {
        lastBytes = bytes;
        lastProgressAt = Date.now();
      } else if (Date.now() - lastProgressAt >= stallMs) {
        reportUnhealthy();
      }
    } catch {
      // A single unavailable stats sample is not a connection failure.
    } finally {
      pollInFlight = false;
    }
  };

  peer.addEventListener("connectionstatechange", onStateChange);
  peer.addEventListener("iceconnectionstatechange", onStateChange);
  const pollTimer = window.setInterval(() => void poll(), pollMs);
  void poll();

  return () => {
    stopped = true;
    clearDisconnectTimer();
    window.clearInterval(pollTimer);
    peer.removeEventListener("connectionstatechange", onStateChange);
    peer.removeEventListener("iceconnectionstatechange", onStateChange);
  };
}
