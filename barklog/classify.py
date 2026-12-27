"""YAMNet wrapper: one 0.975 s window of 16 kHz mono audio in, a bark score out."""

from __future__ import annotations

import hashlib
import math
import os
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .config import data_dir
from .denoise import denoise

SAMPLE_RATE = 16_000
WINDOW = 15_600  # samples, fixed by the model
HOP = 7_800  # 50 % overlap, so a short bark is always whole in some window

# "Dog" rather than the narrower "Bark": at equal false alarms it finds far more barks
# when there is background noise. docs/tuning.md has the numbers.
BARK_LABEL = "Dog"

# YAMNet lists cats, farm animals, birds and so on after the dogs and before music. These are
# the ones among them that can also mean a dog.
ANIMALS = ("Cat", "Music")
GROUPS = {
    "Livestock, farm animals, working animals",
    "Fowl",
    "Wild animals",
    "Bird",
    "Canidae, dogs, wolves",
}

MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/audio_classifier/"
    "yamnet/float32/1/yamnet.tflite"
)
MODEL_SHA256 = "4d8b4a53282dc83ef04e3e7dbc4fbc98082e34e44ed798e16c3a0cdd4c584faf"


class ModelError(Exception):
    pass


def model_path() -> Path:
    return data_dir() / "yamnet.tflite"


def download_model(path: Path | None = None) -> Path:
    """Fetch the model unless an intact copy is already there."""
    path = path or model_path()
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == MODEL_SHA256:
        return path
    try:
        with urllib.request.urlopen(MODEL_URL, timeout=60) as response:
            data = response.read()
    except OSError as e:
        raise ModelError(f"could not download the model from {MODEL_URL}: {e}") from e
    if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
        raise ModelError("the downloaded model does not match its checksum, not using it")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return path


@dataclass
class Result:
    score: float  # how much it is a dog, 0..1. A ranking, not a probability.
    top_label: str  # the most likely sound of all 521 classes


class Classifier:
    def __init__(self, path: Path | None = None):
        from ai_edge_litert.interpreter import Interpreter

        path = path or model_path()
        if not path.exists():
            raise ModelError("model not found, run `barklog download-model` first")
        with zipfile.ZipFile(path) as z:  # the label list is packed into the model file
            self.labels = z.read("yamnet_label_list.txt").decode().splitlines()
        self._bark = self.labels.index(BARK_LABEL)
        first, end = (self.labels.index(label) for label in ANIMALS)
        self._others = [i for i in range(first, end) if self.labels[i] not in GROUPS]
        self._model = Interpreter(model_path=str(path), num_threads=1)
        self._model.allocate_tensors()
        self._input = self._model.get_input_details()[0]["index"]
        self._output = self._model.get_output_details()[0]["index"]

    def scores(self, window: np.ndarray) -> np.ndarray:
        self._model.set_tensor(self._input, window.astype(np.float32, copy=False))
        self._model.invoke()
        return self._model.get_tensor(self._output)[0]

    def __call__(self, window: np.ndarray) -> Result:
        scores = self.scores(window)
        return Result(self._dog(window, scores), self.labels[int(scores.argmax())])

    def _dog(self, window: np.ndarray, scores: np.ndarray) -> float:
        """How much it is a dog, heard twice: as it is and without steady noise. A bark does well
        both times. Most other sounds do well at most once."""
        dog = float(scores[self._bark])
        if scores[self._others].max() > dog:
            return 0.0  # a hen or a cat also sounds a little like a dog, but more like itself
        return math.sqrt(dog * float(self.scores(denoise(window))[self._bark]))
