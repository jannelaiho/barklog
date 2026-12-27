"""Cut the network for an ESP32-S3 out of barklog's own model, and check that it hears the same.

    python tools/esp32_model.py yamnet_esp32.tflite [RECORDING ...]

The model starts with a few steps that turn sound into a picture of its pitches. TensorFlow Lite
for Microcontrollers can't run those as they are. Everything after them already uses 8-bit
numbers, which is what such a board is fast at, so that part is taken over byte for byte.
`log_mel` shows what the firmware has to do itself.

With recordings it compares how much each window sounds like barking to the two. Install
`tflite-micro` to compare with the code that runs on such boards, and to see how much memory it
takes. There are ready packages for Linux only. It uses the plain version of that code, not
Espressif's faster one, which runs only on the board.
"""

import sys
from pathlib import Path

import flatbuffers
import numpy as np
from ai_edge_litert import schema_py_generated as schema
from ai_edge_litert.interpreter import Interpreter

from barklog.capture import audio_file
from barklog.classify import SAMPLE_RATE, Classifier, download_model
from barklog.config import Detection

FRAME, STEP, FFT = 400, 160, 512  # samples
BANDS, LOWEST, HIGHEST = 64, 125.0, 7500.0  # how many, and Hz
ARENA = 1_000_000  # bytes to try it in, more than enough


def mel(hz: np.ndarray | float) -> np.ndarray:
    return 1127 * np.log1p(np.asarray(hz) / 700)


def mel_weights() -> np.ndarray:
    """How much each of the 257 pitches of the FFT counts in each band."""
    edges = np.linspace(mel(LOWEST), mel(HIGHEST), BANDS + 2)
    low, middle, high = edges[:-2], edges[1:-1], edges[2:]
    pitch = mel(np.linspace(0, SAMPLE_RATE / 2, FFT // 2 + 1))[:, None]
    rising, falling = (pitch - low) / (middle - low), (high - pitch) / (high - middle)
    return np.maximum(0, np.minimum(rising, falling)).astype(np.float32)


HANN = np.hanning(FRAME + 1)[:-1].astype(np.float32)
WEIGHTS = mel_weights()


def log_mel(window: np.ndarray) -> np.ndarray:
    """One window of sound as 96 moments of 64 bands. The FFT's magnitude, not its square."""
    frames = np.lib.stride_tricks.sliding_window_view(window, FRAME)[::STEP]
    level = np.abs(np.fft.rfft(frames * HANN, FFT, axis=1)).astype(np.float32)
    return np.log(level @ WEIGHTS + np.float32(0.001))


def cut(model: bytes) -> bytes:
    """The model from its first convolution to its last 8-bit result."""
    whole = schema.ModelT.InitFromPackedBuf(model, 0)
    graph = whole.subgraphs[0]
    kinds = [
        max(code.builtinCode, code.deprecatedBuiltinCode)
        for code in (whole.operatorCodes[op.opcodeIndex] for op in graph.operators)
    ]
    first = kinds.index(schema.BuiltinOperator.CONV_2D)
    last = kinds.index(schema.BuiltinOperator.DEQUANTIZE)
    graph.operators = graph.operators[first:last]
    graph.inputs = [graph.operators[0].inputs[0]]
    graph.outputs = [graph.operators[-1].outputs[0]]
    for i in (*graph.inputs, *graph.outputs):
        if graph.tensors[i].type != schema.TensorType.INT8:
            raise SystemExit("this model is not 8-bit inside, so it can't be cut like this")

    # Leave out all that belonged to the first steps. Numbers point into these lists.
    used = sorted({int(i) for op in graph.operators for i in (*op.inputs, *op.outputs) if i >= 0})
    new = {-1: -1} | {old: i for i, old in enumerate(used)}
    graph.tensors = [graph.tensors[i] for i in used]
    for op in graph.operators:
        op.inputs = [new[int(i)] for i in op.inputs]
        op.outputs = [new[int(i)] for i in op.outputs]
    graph.inputs = [new[int(i)] for i in graph.inputs]
    graph.outputs = [new[int(i)] for i in graph.outputs]

    codes = sorted({op.opcodeIndex for op in graph.operators})
    whole.operatorCodes = [whole.operatorCodes[i] for i in codes]
    for op in graph.operators:
        op.opcodeIndex = codes.index(op.opcodeIndex)

    buffers = [whole.buffers[0]]  # the first one is empty and stands for "no data"
    for tensor in graph.tensors:
        if tensor.buffer:
            buffers.append(whole.buffers[tensor.buffer])
            tensor.buffer = len(buffers) - 1
    whole.buffers = buffers
    whole.metadata = whole.metadataBuffer = whole.signatureDefs = None

    builder = flatbuffers.Builder(len(model))
    builder.Finish(whole.Pack(builder), b"TFL3")
    return bytes(builder.Output())


class OnBoard(Classifier):
    """barklog's classifier with the cut model in it, run as a board would."""

    def __init__(self, path: Path, model: bytes):
        super().__init__(path)
        self._cut = Interpreter(model_content=model)
        self._cut.allocate_tensors()
        self._picture = self._cut.get_input_details()[0]
        self._result = self._cut.get_output_details()[0]
        self.micro = None
        try:
            from tflite_micro import runtime
        except ImportError:
            return  # main says which of the two ran
        self.micro = runtime.Interpreter.from_bytes(model, arena_size=ARENA)

    def scores(self, window: np.ndarray) -> np.ndarray:
        scale, zero = self._picture["quantization"]
        # Halves go away from zero, as in the model's own step. np.round would take the even one.
        steps = log_mel(window) / np.float32(scale)
        steps = np.trunc(steps + np.copysign(0.5, steps)) + zero
        picture = np.clip(steps, -128, 127).astype(np.int8).reshape(self._picture["shape"])
        if self.micro:
            self.micro.set_input(picture, 0)
            self.micro.invoke()
            raw = self.micro.get_output(0)
        else:
            self._cut.set_tensor(self._picture["index"], picture)
            self._cut.invoke()
            raw = self._cut.get_tensor(self._result["index"])
        scale, zero = self._result["quantization"]
        return (raw[0].astype(np.float32) - zero) * np.float32(scale)


def main(out: Path, recordings: list[Path]) -> None:
    if out.suffix != ".tflite":  # such as the first of *.wav, which would be overwritten
        sys.exit(f"{out}: the first name is the file to write, and it must end in .tflite")
    path = download_model()
    model = cut(path.read_bytes())
    out.write_bytes(model)
    print(f"{out}: {len(model):,} bytes")

    ours, board = Classifier(path), OnBoard(path, model)
    if board.micro:
        print("runs in TensorFlow Lite for Microcontrollers, which used this much memory:")
        sys.stdout.flush()  # the next lines come from C++ and would overtake
        board.micro.print_allocations()
    else:
        print("tflite-micro is not installed, so this used the ordinary TensorFlow Lite")
    if not recordings:
        return

    pairs = np.array(
        [
            (ours(window.samples).score, board(window.samples).score)
            for recording in recordings
            for window in audio_file(recording)
        ]
    )
    apart = np.abs(pairs[:, 0] - pairs[:, 1])
    limit = Detection().threshold
    barks = pairs >= limit
    print(f"{len(pairs)} windows of {len(recordings)} recordings")
    some = pairs.max(axis=1) > 0
    same = np.sum(apart[some] == 0)
    print(f"{some.sum()} of them sound at all like barking to either, {same} with the same score")
    print(f"largest difference, on a scale from 0 to 1: {apart.max():.3f}")
    print(
        f"at or above {limit}: {barks[:, 0].sum()} with barklog's model, {barks[:, 1].sum()} here,"
    )
    print(f"  and {np.sum(barks[:, 0] != barks[:, 1])} windows are on different sides of it")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]), [Path(p) for p in sys.argv[2:]])
