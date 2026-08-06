import {
  monitorPeerHealth,
  waitForPeerConnected,
  waitForRtpFlow,
} from "./webrtc-health";

type TurnCredentials = {
  urls: string[];
  username: string;
  credential: string;
};

type WhepReceiverOptions = {
  url: string;
  token: string;
  turn: TurnCredentials;
  onDisconnected: () => void;
};

function waitForIceGathering(peer: RTCPeerConnection, timeoutMs = 10_000) {
  if (peer.iceGatheringState === "complete") return Promise.resolve();
  return new Promise<void>((resolve, reject) => {
    const timeout = window.setTimeout(() => {
      cleanup();
      reject(new Error("The live music connection timed out."));
    }, timeoutMs);
    const onChange = () => {
      if (peer.iceGatheringState === "complete") {
        cleanup();
        resolve();
      }
    };
    const cleanup = () => {
      window.clearTimeout(timeout);
      peer.removeEventListener("icegatheringstatechange", onChange);
    };
    peer.addEventListener("icegatheringstatechange", onChange);
  });
}

function proxiedSessionUrl(location: string, responseUrl: string) {
  const parsed = new URL(location, responseUrl);
  const prefix = "/studio-webrtc";
  const pathname = parsed.pathname.startsWith(prefix)
    ? parsed.pathname
    : `${prefix}${parsed.pathname}`;
  return `${pathname}${parsed.search}`;
}

export class WhepReceiver {
  private readonly options: WhepReceiverOptions;
  private peer: RTCPeerConnection | null = null;
  private sessionUrl: string | null = null;
  private closed = false;
  private disconnected = false;
  private stopHealthMonitor: (() => void) | null = null;

  constructor(options: WhepReceiverOptions) {
    this.options = options;
  }

  async connect() {
    if (!("RTCPeerConnection" in window)) {
      throw new Error("This browser cannot play the live Studio monitor.");
    }

    const stream = new MediaStream();
    let resolveAudioTrack: (() => void) | null = null;
    const audioTrackReady = new Promise<void>((resolve) => {
      resolveAudioTrack = resolve;
    });
    const peer = new RTCPeerConnection({
      iceServers: [
        { urls: "stun:stun.l.google.com:19302" },
        {
          urls: this.options.turn.urls,
          username: this.options.turn.username,
          credential: this.options.turn.credential,
        },
      ],
    });
    this.peer = peer;
    peer.addTransceiver("audio", { direction: "recvonly" });
    peer.addEventListener("track", (event) => {
      if (event.track.kind !== "audio") return;
      stream.addTrack(event.track);
      resolveAudioTrack?.();
      resolveAudioTrack = null;
    });
    const offer = await peer.createOffer();
    await peer.setLocalDescription(offer);
    await waitForIceGathering(peer);
    const localDescription = peer.localDescription;
    if (!localDescription?.sdp) {
      throw new Error("The browser could not prepare live music monitoring.");
    }

    const response = await fetch(this.options.url, {
      method: "POST",
      headers: {
        "Content-Type": "application/sdp",
        "X-Studio-Monitor-Token": this.options.token,
      },
      body: localDescription.sdp,
      cache: "no-store",
    });
    if (!response.ok) {
      const detail = await response.text();
      throw new Error(detail || `Live music connection failed (${response.status}).`);
    }

    const answer = await response.text();
    const location = response.headers.get("Location");
    if (location) this.sessionUrl = proxiedSessionUrl(location, response.url);
    await peer.setRemoteDescription({ type: "answer", sdp: answer });
    if (stream.getAudioTracks().length === 0) {
      let trackTimeout: number | null = null;
      try {
        await Promise.race([
          audioTrackReady,
          new Promise<never>((_resolve, reject) => {
            trackTimeout = window.setTimeout(
              () => reject(new Error("The station sent no monitor audio.")),
              10_000,
            );
          }),
        ]);
      } finally {
        if (trackTimeout !== null) window.clearTimeout(trackTimeout);
      }
    }
    await waitForPeerConnected(
      peer,
      "The live music connection could not reach the station.",
    );
    await waitForRtpFlow(
      peer,
      "inbound-rtp",
      "The station sent no monitor audio.",
    );
    if (this.closed) throw new Error("The live music connection was closed.");
    this.stopHealthMonitor = monitorPeerHealth(peer, "inbound-rtp", () => {
      if (this.closed || this.disconnected) return;
      this.disconnected = true;
      this.options.onDisconnected();
    });
    return stream;
  }

  async close() {
    if (this.closed) return;
    this.closed = true;
    this.stopHealthMonitor?.();
    this.stopHealthMonitor = null;
    const sessionUrl = this.sessionUrl;
    this.sessionUrl = null;
    this.peer?.close();
    this.peer = null;
    if (!sessionUrl) return;
    try {
      await fetch(sessionUrl, {
        method: "DELETE",
        headers: {
          "If-Match": "*",
          "X-Studio-Monitor-Token": this.options.token,
        },
        keepalive: true,
      });
    } catch {
      // MediaMTX also closes the reader when the peer connection ends.
    }
  }
}
