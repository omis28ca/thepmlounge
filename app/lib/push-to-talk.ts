/**
 * Tracks one physical press-and-hold gesture at a time.
 *
 * The generation number lets asynchronous microphone startup verify that the
 * original press is still held before it puts anything on air. Releasing the
 * hold invalidates that generation immediately.
 */
export class PushToTalkLatch {
  private generation = 0;
  private held = false;

  press(): number | null {
    if (this.held) return null;
    this.held = true;
    this.generation += 1;
    return this.generation;
  }

  release(): boolean {
    if (!this.held) return false;
    this.held = false;
    this.generation += 1;
    return true;
  }

  isHeld(generation?: number): boolean {
    return (
      this.held &&
      (generation === undefined || generation === this.generation)
    );
  }
}

type StoppableTrack = { stop: () => void };
type StoppableStream = { getTracks: () => StoppableTrack[] };

export function stopMediaTracks(stream: StoppableStream | null | undefined) {
  stream?.getTracks().forEach((track) => track.stop());
}
