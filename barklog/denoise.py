"""Takes steady noise such as rain or a washing machine out of one window of sound."""

from __future__ import annotations

import numpy as np

FRAME = 512  # samples, 32 ms
STEP = FRAME // 2
QUIETEST = 0.3  # noise is as loud as this share of the frames, the quietest ones
STRENGTH = 1.5  # how much more than that is taken away
KEEP = 0.1  # what stays of pure noise. Removing all of it leaves chirps that sound like birds.
HOLD = 0.5  # share of the frame before that is kept at least, so a bark does not end abruptly

# Applied before and after the change. Squared, two overlapping halves add up to one.
SHAPE = np.sqrt(np.hanning(FRAME + 1)[:-1]).astype(np.float32)


def denoise(window: np.ndarray) -> np.ndarray:
    """A bark comes and goes within a window, steady noise doesn't. So whatever is there all the
    time, at each pitch, is noise. It needs nothing from the windows before."""
    length = len(window)
    padded = np.pad(window, (STEP, STEP + -length % STEP))
    frames = np.lib.stride_tricks.sliding_window_view(padded, FRAME)[::STEP]
    spectrum = np.fft.rfft(frames * SHAPE, axis=1)

    level = np.abs(spectrum)
    level[:, 1:-1] = (level[:, :-2] + level[:, 1:-1] + level[:, 2:]) / 3
    whole = level[1 : length // STEP]  # leaves out frames that are partly padding
    noise = np.quantile(whole, QUIETEST, axis=0)
    gain = np.clip(1 - STRENGTH * noise / np.maximum(level, 1e-9), KEEP, 1)
    gain[1:] = np.maximum(gain[1:], HOLD * gain[:-1])

    cleaned = np.fft.irfft(spectrum * gain, axis=1) * SHAPE
    out = np.zeros(len(padded), np.float32)
    for first in (0, 1):  # frames two steps apart don't overlap
        joined = cleaned[first::2].ravel()
        out[first * STEP : first * STEP + len(joined)] += joined
    return out[STEP : STEP + length]
