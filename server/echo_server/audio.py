import numpy as np


def apply_gain(pcm: np.ndarray, gain_db: float) -> np.ndarray:
    """int16 → int16 con ganancia y recorte."""
    g = 10 ** (gain_db / 20)
    return np.clip(pcm.astype(np.float32) * g, -32768, 32767).astype(np.int16)


def earcon() -> bytes:
    """Aviso corto y suave de "te escuché": dos tonos ascendentes, ~160 ms, PCM16 16 kHz."""
    sr = 16000
    parts = []
    for freq in (660, 990):
        t = np.arange(int(sr * 0.07)) / sr
        env = np.sin(np.pi * t / t[-1])  # sin clics al empezar/terminar
        parts.append(0.18 * env * np.sin(2 * np.pi * freq * t))
        parts.append(np.zeros(int(sr * 0.01)))
    return (np.concatenate(parts) * 32767).astype(np.int16).tobytes()


def dbfs(pcm: np.ndarray) -> float:
    if pcm.size == 0:
        return -90.0
    rms = float(np.sqrt(np.mean(pcm.astype(np.float32) ** 2)))
    return 20 * np.log10(max(rms, 1.0) / 32768)
