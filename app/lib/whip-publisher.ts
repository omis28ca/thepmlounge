import {
  monitorPeerHealth,
  waitForPeerConnected,
  waitForRtpFlow,
} from "./webrtc-health";

type WhipPublisherOptions = {
  url: string;
  token: string;
  stream: MediaStream;
  onDisconnected: (message: string) => void;
};

function waitForIceGathering(peer: RTCPeerConnection, timeoutMs = 10_000) {
  if (peer.iceGatheringState === "complete") return Promise.resolve();
  return new Promise<void>((resolve, reject) => {
    const timeout = window.setTimeout(() => {
      cleanup();
      reject(new Error("The microphone connection timed out."));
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

export class WhipPublisher {
  private readonly options: WhipPublisherOptions;
  private peer: RTCPeerConnection | null = null;
  private sessionUrl: string | null = null;
  private closed = false;
  private stopHealthMonitor: (() => void) | null = null;

  constructor(options: WhipPublisherOptions) {
    this.options = options;
  }

  async connect() {
    if (!("RTCPeerConnection" in window)) {
      throw new Error("This browser does not support live microphone broadcasting.");
    }
    const peer = new RTCPeerConnection();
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

    const response = await fetch(this.options.url, {
      method: "POST",
      headers: {
        "Content-Type": "application/sdp",
        "X-Studio-Publish-Token": this.options.token,
      },
      body: localDescription.sdp,
      cache: "no-store",
    });
    if (!response.ok) {
      const detail = await response.text();
      throw new Error(detail || `Microphone connection failed (${response.status}).`);
    }
    const answer = await response.text();
    const location = response.headers.get("Location");
    if (location) this.sessionUrl = proxiedSessionUrl(location, response.url);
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
          "X-Studio-Publish-Token": this.options.token,
        },
        keepalive: true,
      });
    } catch {
      // MediaMTX also closes the publisher when the peer connection ends.
    }
  }
}
