"""The network cut out for a small board, and counting with fewer windows."""

import sys
from pathlib import Path

import numpy as np
import pytest

from barklog.capture import audio_file
from barklog.classify import Classifier, ModelError, download_model

TOOLS = Path(__file__).parent.parent / "tools"
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module", autouse=True)
def tools_on_path():
    sys.path.insert(0, str(TOOLS))
    yield
    sys.path.remove(str(TOOLS))


@pytest.fixture(scope="module")
def model():
    try:
        return download_model()
    except ModelError as e:
        pytest.skip(str(e))


def test_the_cut_network_hears_the_same(model):
    import esp32_model

    ours, board = Classifier(model), esp32_model.OnBoard(model, esp32_model.cut(model.read_bytes()))
    windows = [w.samples for name in ("dog", "baby") for w in audio_file(FIXTURES / f"{name}.wav")]
    expected = [ours(w).score for w in windows]
    assert max(expected) > 0.5 and min(expected) < 0.05
    assert [board(w).score for w in windows] == pytest.approx(expected, abs=0.05)


def test_the_cut_network_leaves_out_what_a_small_board_cannot_do(model):
    import esp32_model
    from ai_edge_litert import schema_py_generated as schema

    small = schema.ModelT.InitFromPackedBuf(esp32_model.cut(model.read_bytes()), 0)
    codes = {max(c.builtinCode, c.deprecatedBuiltinCode) for c in small.operatorCodes}
    kinds = schema.BuiltinOperator
    assert codes == {
        kinds.CONV_2D,
        kinds.DEPTHWISE_CONV_2D,
        kinds.MEAN,
        kinds.FULLY_CONNECTED,
        kinds.LOGISTIC,
    }
    graph = small.subgraphs[0]
    ends = [graph.tensors[i] for i in (*graph.inputs, *graph.outputs)]
    assert [t.type for t in ends] == [schema.TensorType.INT8] * 2


def test_the_second_run_matters_only_if_the_first_leaves_a_chance():
    from evaluate_esp32 import second_run_matters

    assert second_run_matters([0.02, 0.9], 0.1)
    assert not second_run_matters([0.009, 1.0], 0.1)  # the root of 0.009 is below 0.1
    assert not second_run_matters([0.9], 0.1)  # another animal scored higher, so there was none


def test_longer_steps_can_miss_a_short_bark():
    from evaluate_esp32 import average, bouts

    # Loud in three windows of the grid, a quarter of a second apart.
    heard = np.array([[score, 0] for score in [0, 0, 0, 0.5, 0.5, 0.5, 0, 0, 0, 0, 0, 0]])

    def found(steps, min_windows):
        return average([heard], steps, lambda h: bouts(h[:, 0], steps, min_windows) > 0)

    assert found(2, 2) == 0.5  # only if the first window starts at the right moment
    assert found(2, 1) == 1
    assert found(4, 2) == 0
    assert found(4, 1) == 0.75
