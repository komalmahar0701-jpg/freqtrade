"""Hearing and speaking Hindi. Everything runs on this computer."""

import hashlib
import queue
import re
import tarfile
import threading
import time
import urllib.request
from pathlib import Path


RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
HEAR = "sherpa-onnx-whisper-turbo"
SPEAK = "vits-piper-hi_IN-priyamvada-medium"
DOWNLOADS = {
    HEAR: (
        "asr-models",
        "b11acbbcd660b44a8e0df33724feb5aaa709cf65668f2823d59f656312544f22",
    ),
    SPEAK: (
        "tts-models",
        "399d91cc97eb288725633261f26b715f9a971e3bf7ec4fa1d7910cd0080d37eb",
    ),
}
RATE = 16000
BLOCK = RATE // 10  # a tenth of a second


class VoiceError(Exception):
    """A problem to show to the user."""


class _Watched:
    """A file that reports how far it has been read. Unpacking takes a minute or two."""

    def __init__(self, file, progress, cancelled):
        self.file, self.progress, self.cancelled = file, progress, cancelled

    def read(self, size: int) -> bytes:
        if self.cancelled():
            raise InterruptedError
        if self.file.tell() % (1 << 22) < size:
            self.progress(self.file.tell())
        return self.file.read(size)


def speakable(text: str) -> str:
    text = re.sub(r"https?://\S+", "लिंक", text)
    return re.sub(r"[*_#`|<>•→]", " ", text).strip()


def split_sentences(text: str) -> tuple[list[str], str]:
    """Complete sentences, and the unfinished rest."""
    parts = re.split(r"(?<=[।?!\n])|(?<=\.)(?=\s)", text)
    return [part for part in parts[:-1] if part.strip()], parts[-1]


class SpeechEnd:
    """Decides from the loudness of each block when the user has finished talking."""

    def __init__(self):
        self.quietest = 1.0
        self.loud = self.quiet = self.blocks = 0

    def add(self, loudness: float) -> str:
        self.blocks += 1
        self.quietest = min(self.quietest, loudness)
        if loudness > max(0.008, self.quietest * 3):
            self.loud += 1
            self.quiet = 0
        else:
            self.quiet += 1
        if self.loud >= 2 and (self.quiet >= 12 or self.blocks >= 300):
            return "done"
        if self.loud < 2 and self.blocks >= 80:
            return "nothing"
        return "listening"


class Voice:
    def __init__(self, folder: Path):
        self.folder = folder
        self.recognizer = None
        self.speaker = None
        self.waiting = ""
        self.sentences: queue.Queue = queue.Queue()
        self.turn = 0
        self.worker: threading.Thread | None = None

    # -- setup ------------------------------------------------------------

    def install(self, progress, cancelled) -> None:
        for name, (release, checksum) in DOWNLOADS.items():
            if (self.folder / name).is_dir():
                continue
            self.folder.mkdir(parents=True, exist_ok=True)
            archive = self.folder / f"{name}.part"
            url = f"{RELEASES}/{release}/{name}.tar.bz2"
            digest = hashlib.sha256()
            with urllib.request.urlopen(url, timeout=60) as response, archive.open("wb") as out:
                total, done = int(response.headers.get("Content-Length") or 0), 0
                while data := response.read(1 << 20):
                    if cancelled():
                        return
                    out.write(data)
                    digest.update(data)
                    done += len(data)
                    if total:
                        progress(f"आवाज़ का डाउनलोड: {done * 100 // total}%")
            if digest.hexdigest() != checksum:
                archive.unlink()
                raise VoiceError("आवाज़ की फ़ाइल अधूरी या बदली हुई मिली। दोबारा कोशिश करें।")
            unpacked = self.folder / "unpacking"
            size = archive.stat().st_size
            with archive.open("rb") as raw:
                watched = _Watched(
                    raw,
                    lambda done, size=size: progress(f"आवाज़ खोल रहा हूँ: {done * 100 // size}%"),
                    cancelled,
                )
                try:
                    with tarfile.open(fileobj=watched, mode="r|bz2") as tar:
                        tar.extractall(unpacked, filter="data")
                except InterruptedError:
                    return
            (unpacked / name).rename(self.folder / name)
            archive.unlink()

    def load(self) -> None:
        if self.recognizer is None:
            import sherpa_onnx

            model = str(self.folder / HEAR / "turbo")
            self.recognizer = sherpa_onnx.OfflineRecognizer.from_whisper(
                encoder=f"{model}-encoder.int8.onnx",
                decoder=f"{model}-decoder.int8.onnx",
                tokens=f"{model}-tokens.txt",
                language="hi",
                num_threads=4,
            )
        if self.speaker is None:
            from piper import PiperVoice

            self.speaker = PiperVoice.load(next((self.folder / SPEAK).glob("*.onnx")))

    # -- hearing ----------------------------------------------------------

    def record(self, cancelled):
        """Listen until the user stops talking. None if nothing was said."""
        import numpy as np
        import sounddevice as sd

        blocks, end = [], SpeechEnd()
        try:
            with sd.InputStream(samplerate=RATE, channels=1, dtype="float32") as microphone:
                while not cancelled():
                    block = microphone.read(BLOCK)[0][:, 0]
                    blocks.append(block)
                    state = end.add(float(np.sqrt(np.mean(block**2))))
                    if state != "listening":
                        return np.concatenate(blocks) if state == "done" else None
        except sd.PortAudioError as error:
            raise VoiceError(
                "माइक नहीं चला। Settings → Privacy & security → Microphone में "
                f"'Let desktop apps access your microphone' चालू करें।\n({error})"
            ) from error
        return None

    def transcribe(self, audio) -> str:
        stream = self.recognizer.create_stream()
        stream.set_option("max_tokens_per_second", "40")
        stream.accept_waveform(RATE, audio)
        self.recognizer.decode_stream(stream)
        return stream.result.text.strip()

    def listen(self, status, cancelled) -> str:
        self.hush()
        self.install(status, cancelled)
        if cancelled():
            return ""
        if self.recognizer is None:
            status("आवाज़ तैयार कर रहा हूँ…")
            self.load()
        status("🎤 बोलिए, सुन रहा हूँ…")
        audio = self.record(cancelled)
        if audio is None or cancelled():
            return ""
        status("समझ रहा हूँ…")
        return self.transcribe(audio)

    # -- speaking ---------------------------------------------------------

    def say(self, text: str, last: bool = False) -> None:
        """Takes the answer piece by piece and speaks each sentence once it is complete."""
        sentences, self.waiting = split_sentences(self.waiting + text)
        if last:
            sentences.append(self.waiting)
            self.waiting = ""
        for sentence in map(speakable, sentences):
            if sentence:
                self.sentences.put((self.turn, sentence))
        if self.worker is None:
            self.worker = threading.Thread(target=self._speak_all, daemon=True)
            self.worker.start()

    def hush(self) -> None:
        self.turn += 1
        self.waiting = ""

    def _speak_all(self) -> None:
        import sounddevice as sd

        while True:
            turn, sentence = self.sentences.get()
            try:
                for chunk in self.speaker.synthesize(sentence) if turn == self.turn else ():
                    audio, step = chunk.audio_int16_array, chunk.sample_rate // 10
                    with sd.OutputStream(chunk.sample_rate, channels=1, dtype="int16") as out:
                        for start in range(0, len(audio), step):
                            if turn != self.turn:
                                break
                            out.write(audio[start : start + step].reshape(-1, 1))
            except Exception:  # no speakers: the answer is on the screen anyway
                time.sleep(0.1)
