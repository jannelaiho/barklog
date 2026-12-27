"""YAMNet wrapper: one 0.975 s window of 16 kHz mono audio in, scores out."""

from __future__ import annotations

import hashlib
import math
import os
import urllib.request
import zipfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .config import data_dir
from .denoise import denoise
from .events import BARKING
from .sounds import SOUNDS

SAMPLE_RATE = 16_000
WINDOW = 15_600  # samples, fixed by the model
HOP = 7_800  # 50 % overlap, so a short bark is always whole in some window

# "Dog" rather than the narrower "Bark": at equal false alarms it finds far more barks
# when there is background noise. docs/tuning.md has the numbers.
BARK_LABEL = "Dog"

# Raise this when a change gives the same sound another score, so that calibration data from
# before it can be told apart.
SCORING = 1

# YAMNet lists cats, farm animals, birds and so on after the dogs and before music. A window that
# scores higher as one of them is no bark, except for the two kinds below.
ANIMALS = ("Cat", "Music")
# Names for many animals at once, which can also mean a dog.
GROUPS = {
    "Livestock, farm animals, working animals",
    "Fowl",
    "Wild animals",
    "Bird",
    "Canidae, dogs, wolves",
}
# Sounds that are no voice, and animals whose voice is nothing like a bark. The model hears them in
# rain and other steady noise, where they hid real barks. Leaving out frogs and insects kept no
# false alarm away in the clips of docs/tuning.md. For the others that was not measured.
NO_VOICE = {
    "Hiss",
    "Clip-clop",
    "Cowbell",
    "Bird flight, flapping wings",
    "Rodents, rats, mice",
    "Mouse",
    "Patter",
    "Insect",
    "Cricket",
    "Mosquito",
    "Fly, housefly",
    "Buzz",
    "Bee, wasp, etc.",
    "Frog",
    "Croak",
    "Snake",
    "Rattle",
    "Whale vocalization",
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
    others: dict[str, float] = field(default_factory=dict)  # the same for each sound that is on
    own: float | None = None  # above 0 for your own dog, if barklog has learned it

    @property
    def scores(self) -> dict[str, float]:
        return {BARKING: self.score} | self.others


class Classifier:
    def __init__(
        self,
        path: Path | None = None,
        sounds: Iterable[str] = (),
        own_dog: Callable[[np.ndarray], np.ndarray] | None = None,
        floors: Mapping[str, float] | None = None,
        other_animals: bool = True,
    ):
        """`floors` has the lowest score that matters for each kind of sound. One below it may
        come out as 0, which saves the slow second run. Without it, every score is exact.
        Without `other_animals`, a window that scores higher as another animal still counts as a
        bark. Only tools/evaluate_esc50.py asks for that, to measure what leaving them out costs."""
        from ai_edge_litert.interpreter import Interpreter

        path = path or model_path()
        if not path.exists():
            raise ModelError("model not found, run `barklog download-model` first")
        with zipfile.ZipFile(path) as z:  # the label list is packed into the model file
            self.labels = z.read("yamnet_label_list.txt").decode().splitlines()
        self._bark = self.labels.index(BARK_LABEL)
        first, end = (self.labels.index(label) for label in ANIMALS)
        others = [i for i in range(first, end) if self.labels[i] not in GROUPS | NO_VOICE]
        self._others = others if other_animals else []
        self._sounds = {
            kind: (self._find(SOUNDS[kind].labels), self._find(SOUNDS[kind].unless))
            for kind in sounds
        }
        self._own_dog = own_dog
        self._floors = dict(floors or {})
        self._model = Interpreter(model_path=str(path), num_threads=1)
        self._model.allocate_tensors()
        self._input = self._model.get_input_details()[0]["index"]
        self._output = self._model.get_output_details()[0]["index"]

    def _find(self, names: Iterable[str]) -> list[int]:
        return [self.labels.index(name) for name in names]

    def scores(self, window: np.ndarray) -> np.ndarray:
        self._model.set_tensor(self._input, window.astype(np.float32, copy=False))
        self._model.invoke()
        return self._model.get_tensor(self._output)[0]

    def __call__(self, window: np.ndarray) -> Result:
        """Everything is heard twice: as it is and without steady noise. A bark does well both
        times. Most other sounds do well at most once."""
        first = self.scores(window)
        top = self.labels[int(first.argmax())]
        second: np.ndarray | None = None

        def score(kind: str, labels: list[int], unless: list[int]) -> float:
            nonlocal second
            floor = self._floors.get(kind, 0.0)
            once = float(first[labels].max())
            # A hen or a cat also sounds a little like a dog, but more like itself.
            if unless and first[unless].max() > once:
                return 0.0
            # The second score is at most 1, so this is the most the result can be.
            if math.sqrt(once) < floor:
                return 0.0
            if second is None:  # not before it is needed, because this is the slow part
                second = self.scores(denoise(window))
            return math.sqrt(once * float(second[labels].max()))

        return Result(
            score(BARKING, [self._bark], self._others),
            top,
            {kind: score(kind, *labels) for kind, labels in self._sounds.items()},
            float(self._own_dog(first)) if self._own_dog else None,
        )
