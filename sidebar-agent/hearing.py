"""Speech to text: the Whisper model, run directly on Microsoft's onnxruntime.

Windows Smart App Control blocks the usual (unsigned) speech libraries. onnxruntime is signed.
"""

import base64
from pathlib import Path

import numpy as np
import onnxruntime


RATE = 16000
WINDOW, HOP, MELS = 400, 160, 128
START, HINDI, TRANSCRIBE, NO_TIMESTAMPS, END = 50258, 50276, 50360, 50364, 50257


def mel_filters() -> np.ndarray:
    """Triangular filters on the Slaney mel scale, as Whisper was trained with."""
    step, corner = 200 / 3, 1000.0
    log_step = np.log(6.4) / 27

    def to_hz(mel):
        above = corner * np.exp(log_step * (mel - corner / step))
        return np.where(mel < corner / step, mel * step, above)

    top = corner / step + np.log(RATE / 2 / corner) / log_step
    edges = to_hz(np.linspace(0, top, MELS + 2))
    bins = np.linspace(0, RATE / 2, WINDOW // 2 + 1)
    rising = (bins - edges[:-2, None]) / np.diff(edges)[:-1, None]
    falling = (edges[2:, None] - bins) / np.diff(edges)[1:, None]
    return np.maximum(0, np.minimum(rising, falling)) * (2 / (edges[2:] - edges[:-2]))[:, None]


def log_mel(audio: np.ndarray) -> np.ndarray:
    padded = np.pad(audio, WINDOW // 2, mode="reflect")
    frames = np.lib.stride_tricks.sliding_window_view(padded, WINDOW)[::HOP][: len(audio) // HOP]
    window = np.hanning(WINDOW + 1)[:-1]
    power = np.abs(np.fft.rfft(frames * window)) ** 2
    mel = np.log10(np.maximum(mel_filters() @ power.T, 1e-10))
    mel = np.maximum(mel, mel.max() - 8)
    return ((mel + 4) / 4).astype(np.float32)


class Hearing:
    def __init__(self, folder: Path):
        def open_model(part: str):
            path = str(folder / f"turbo-{part}.int8.onnx")
            return onnxruntime.InferenceSession(path, providers=["CPUExecutionProvider"])

        self.encoder, self.decoder = open_model("encoder"), open_model("decoder")
        self.tokens = {}
        for line in (folder / "turbo-tokens.txt").read_text().splitlines():
            piece, number = line.split()
            self.tokens[int(number)] = base64.b64decode(piece)

    def transcribe(self, audio: np.ndarray) -> str:
        # Silence after the speech tells the model that the sentence is over.
        audio = audio[: RATE * 29]
        silence = min(RATE * 10, RATE * 30 - len(audio))
        # Whisper sometimes repeats itself forever; nobody says this many tokens in a second.
        most = min(200, 10 + 12 * len(audio) // RATE)
        audio = np.concatenate([audio, np.zeros(silence, np.float32)])
        cross_k, cross_v = self.encoder.run(None, {"mel": log_mel(audio)[None]})
        self_k = self_v = np.zeros((4, 1, 448, 1280), np.float32)
        tokens, offset, heard = [START, HINDI, TRANSCRIBE, NO_TIMESTAMPS], 0, []
        while len(heard) < most:
            logits, self_k, self_v = self.decoder.run(
                None,
                {
                    "tokens": np.array([tokens], np.int64),
                    "in_n_layer_self_k_cache": self_k,
                    "in_n_layer_self_v_cache": self_v,
                    "n_layer_cross_k": cross_k,
                    "n_layer_cross_v": cross_v,
                    "offset": np.array([offset], np.int64),
                },
            )
            offset += len(tokens)
            best = int(logits[0, -1, : END + 1].argmax())
            if best == END:
                break
            heard.append(best)
            tokens = [best]
        return b"".join(self.tokens[t] for t in heard).decode("utf-8", errors="ignore").strip()
