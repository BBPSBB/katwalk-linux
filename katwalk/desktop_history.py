"""Full-resolution session summaries and small, time-aligned chart previews."""

from collections import defaultdict
from dataclasses import dataclass
from math import ceil

MAX_POINTS = 600


@dataclass(slots=True)
class _Bin:
    total: float = 0.0
    count: int = 0

    def add(self, value, count=1):
        self.total += value
        self.count += count


def _pack(seconds, duration, peak=None):
    """Pool per-second sums, weighting each report equally even in partial bins."""
    if not seconds:
        return b""
    size = min(duration, MAX_POINTS)
    bins = [_Bin() for _ in range(size)]
    for second, bucket in seconds.items():
        bins[second * size // duration].add(bucket.total, bucket.count)
    if peak is None:
        # A pulse is a positive byte. Use zero for signal loss.
        return bytes(round(b.total / b.count) if b.count else 0 for b in bins)
    # Speed can be zero while stationary. Reserve 255 for missing tracking
    # and scale the remaining values to the session peak without clipping.
    scale = 254 / peak if peak else 0
    return bytes(round(b.total / b.count * scale) if b.count else 255 for b in bins)


def unpack_timeline(duration, peak, speed, pulse):
    def points(data, missing, scale):
        return [(ceil(i * duration / len(data)), None if value == missing else value * scale)
                for i, value in enumerate(data)]

    return points(speed, 255, (peak or 0) / 254), points(pulse, 0, 1)


class SessionStats:
    """Receiver-thread accumulator, read at Stop after the receiver exits."""

    def __init__(self):
        self._speeds = defaultdict(_Bin)
        self._pulses = defaultdict(_Bin)
        self._heart = _Bin()
        self.hr_peak = None
        self.peak_kmh = None
        self.distance_m = 0.0

    def speed(self, elapsed, kmh, active_dt):
        self._speeds[int(elapsed)].add(kmh)
        self.peak_kmh = max(self.peak_kmh or 0, kmh)
        self.distance_m += kmh * active_dt / 3.6

    def pulse(self, elapsed, bpm):
        self._pulses[int(elapsed)].add(bpm)
        self._heart.add(bpm)
        self.hr_peak = max(self.hr_peak or 0, bpm)

    def packed(self, active_seconds, elapsed):
        # Keep the trailing gap if tracking stopped before the session ended.
        duration = max(ceil(elapsed), max(self._speeds, default=-1) + 1,
                       max(self._pulses, default=-1) + 1)
        distance = self.distance_m if self._speeds else None
        average = distance * 3.6 / active_seconds if distance is not None and active_seconds else None
        hr_avg = self._heart.total / self._heart.count if self._heart.count else None
        return (distance, average, self.peak_kmh, hr_avg, self.hr_peak, duration,
                _pack(self._speeds, duration, self.peak_kmh), _pack(self._pulses, duration))
