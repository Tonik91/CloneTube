type Sample = { position: number; now: number; rate: number };

export function createPlaybackClock() {
  let previous: Sample | undefined;
  let startedAt = 0;
  let played = 0;
  let credited = 0;

  function resume(position: number, now: number, rate: number) {
    previous = { position, now, rate };
    startedAt = now;
    played = 0;
    credited = 0;
  }

  function sample(position: number, now: number, rate: number) {
    if (!previous) return 0;
    const elapsed = now - previous.now;
    const moved = (position - previous.position) * 1000 / previous.rate;
    previous = { position, now, rate };
    // Small differences between clocks cancel out over a continuous interval.
    // Reject abrupt jumps before updating the accumulated media time.
    if (moved < 0 || moved > elapsed + 80) {
      resume(position, now, rate);
      return 0;
    }
    if (!Number.isFinite(moved) || moved === 0 || elapsed <= 0) return 0;
    played += moved;
    const total = Math.min(played, now - startedAt);
    const delta = total - credited;
    credited = total;
    return delta;
  }

  return {
    resume,
    discard() {
      previous = undefined;
    },
    sample,
    stop(position: number, now: number, rate: number) {
      const elapsed = sample(position, now, rate);
      previous = undefined;
      return elapsed;
    },
  };
}
