"""Barrido offline: pasa un WAV crudo del Echo por openWakeWord con varias ganancias.

    python -m echo_server.sweep /data/raw_XXXX.wav [modelo]

Imprime, por ganancia, los picos de puntaje (≥0.1) y cuándo ocurren, más el nivel del audio.
"""

import sys
import wave

import numpy as np
from openwakeword.model import Model

from .audio import apply_gain, dbfs

CHUNK = 1280


def main():
    path = sys.argv[1]
    model_name = sys.argv[2] if len(sys.argv) > 2 else "hey_jarvis"
    with wave.open(path) as w:
        raw = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    print(f"{path}: {raw.size / 16000:.1f}s, nivel crudo {dbfs(raw):.1f} dBFS, pico {np.abs(raw).max()}")

    for gain in (0, 12, 18, 24, 30, 36):
        audio = apply_gain(raw, gain)
        clipped = np.mean(np.abs(audio) >= 32767) * 100
        m = Model(wakeword_models=[model_name], inference_framework="onnx")
        peaks, cur, cur_t = [], 0.0, 0.0
        for i in range(0, audio.size - CHUNK, CHUNK):
            s = max(m.predict(audio[i:i + CHUNK]).values())
            t = i / 16000
            if s >= 0.1:
                if s > cur:
                    cur, cur_t = s, t
            elif cur:
                peaks.append((cur_t, cur))
                cur = 0.0
        if cur:
            peaks.append((cur_t, cur))
        best = max((p for _, p in peaks), default=0.0)
        txt = " ".join(f"{t:.0f}s:{p:.2f}" for t, p in peaks)
        print(f"  +{gain:2d} dB  saturado {clipped:4.1f}%  máx {best:.2f}  picos: {txt}")


if __name__ == "__main__":
    main()
