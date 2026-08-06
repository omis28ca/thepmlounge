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

type WhipPublisherOptions = {
  url: string;
  token: string;
  stream: MediaStream;
  turn: TurnCredentials;
  onDisconnected: (message: string) => void;
};

function waitForIceGathering(peer: RTCPeerConnection, timeoutMs = 10_000) {
  if (peer.iceGatheringState === "complete") return Promise.resolve();
  if (peer.signalingState === "closed") {
    return Promise.reject(new Error("The microphone connection was closed."));
  }
  return new Promise<void>((resolve, reject) => {
    const timeout = window.setTimeout(() => {
      cleanup();
      reject(new Error("The microphone connection timed out."));
    }, timeoutMs);
    const onChange = () => {
      if (peer.iceGatheringState === "complete") {
        cleanup();
        resolve();
      } else if (peer.signalingState === "closed") {
        cleanup();
        reject(new Error("The microphone connection was closed."));
      }
    };
    const cleanup = () => {
      window.clearTimeout(timeout);
      peer.removeEventListener("icegatheringstatechange", onChange);
      peer.removeEventListener("signalingstatechange", onChange);
    };
    peer.addEventListener("icegatheringstatechange", onChange);
    peer.addEventListener("signalingstatechange", onChange);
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

export class WhipPublisher {
  private readonly options: WhipPublisherOptions;
  private peer: RTCPeerConnection | null = null;
  private sessionUrl: string | null = null;
  private closed = false;
  private stopHealthMonitor: (() => void) | null = null;
  private signalingResponse: Promise<Response> | null = null;
  private closePromise: Promise<void> | null = null;

  constructor(options: WhipPublisherOptions) {
    this.options = options;
  }

  async connect() {
    if (this.closed) throw new Error("The microphone connection was closed.");
    if (!("RTCPeerConnection" in window)) {
      throw new Error("This browser does not support live microphone broadcasting.");
    }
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
    for (const track of this.options.stream.getAudioTracks()) {
      peer.addTransceiver(track, {
        direction: "sendonly",
        streams: [this.options.stream],
      });
    }
    const offer = await peer.createOffer();
    await peer.setLocalDescription(offer);
    await waitForIceGathering(peer);
    const localDescription = peer.localDescription;
    if (!localDescription?.sdp) {
      throw new Error("The browser could not prepare the microphone stream.");
    }

    if (this.closed) throw new Error("The microphone connection was closed.");
    const signalingResponse = fetch(this.options.url, {
      method: "POST",
      headers: {
        "Content-Type": "application/sdp",
        "X-Studio-Publish-Token": this.options.token,
      },
      body: localDescription.sdp,
      cache: "no-store",
    }).then((response) => {
      // Capture the cleanup URL before reading the response body. A push-to-talk
      // release can happen while that body is still arriving.
      const location = response.headers.get("Location");
      if (location) this.sessionUrl = proxiedSessionUrl(location, response.url);
      return response;
    });
    this.signalingResponse = signalingResponse;
    let response: Response;
    try {
      response = await signalingResponse;
    } finally {
      if (this.signalingResponse === signalingResponse) {
        this.signalingResponse = null;
      }
    }
    if (this.closed) {
      await this.deleteRemoteSession();
      throw new Error("The microphone connection was closed.");
    }
    if (!response.ok) {
      const detail = await response.text();
      throw new Error(detail || `Microphone connection failed (${response.status}).`);
    }
    const answer = await response.text();
    if (this.closed) {
      await this.deleteRemoteSession();
      throw new Error("The microphone connection was closed.");
    }
    await peer.setRemoteDescription({ type: "answer", sdp: answer });
    await waitForPeerConnected(
      peer,
      "The microphone could not reach the station.",
    );
    await waitForRtpFlow(
      peer,
      "outbound-rtp",
      "The station received no microphone audio.",
    );
    if (this.closed) throw new Error("The microphone connection was closed.");
    this.stopHealthMonitor = monitorPeerHealth(peer, "outbound-rtp", () => {
      if (!this.closed) {
        this.options.onDisconnected("The live microphone connection was interrupted.");
      }
    });
  }

  private async deleteRemoteSession() {
    const sessionUrl = this.sessionUrl;
    if (!sessionUrl) return;
    // Taking the URL before the request makes concurrent connect/close cleanup
    // idempotent: only one caller can issue the remote DELETE.
    this.sessionUrl = null;
    try {
      await fetch(sessionUrl, {
        method: "DELETE",
        headers: {
          "If-Match": "*",
          "X-Studio-Publish-Token": this.options.token,
        },
        keepalive: true,
      });
    } catch {
      // MediaMTX also closes the publisher when the peer connection ends.
    }
  }

  close() {
    if (this.closePromise) return this.closePromise;
    this.closed = true;
    this.stopHealthMonitor?.();
    this.stopHealthMonitor = null;
    // Closing the peer is deliberately synchronous. Remote cleanup may need to
    // wait for an in-flight WHIP response to reveal its Location header.
    this.peer?.close();
    this.peer = null;
    const signalingResponse = this.signalingResponse;
    this.closePromise = (async () => {
      if (signalingResponse) {
        try {
          await signalingResponse;
        } catch {
          // No MediaMTX session URL exists when signaling itself fails.
        }
      }
      await this.deleteRemoteSession();
    })();
    return this.closePromise;
  }
}
