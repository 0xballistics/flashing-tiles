"""The camera reader on computer-made photos of the real print files. They cannot replace photos of the real board."""
import json
from pathlib import Path

import cv2
import pytest

from robot.camera import CannotRead, Reader

PHOTOS = Path(__file__).parent / "photos"
TRUTH = json.loads((PHOTOS / "truth.json").read_text())
photo = lambda name: cv2.imread(str(PHOTOS / f"{name}.jpg"))


@pytest.fixture(scope="module")
def reader():
    r = Reader()
    r.learn_board(photo("empty"))
    r.learn_pieces(photo("start"))
    return r


@pytest.mark.parametrize("name", TRUTH)
def test_reads_every_square(reader, name):
    squares, sure, _ = reader.read(photo(name))
    assert squares == TRUTH[name] and len(sure) == 64 and all(0 <= c <= 1 for c in sure)


@pytest.mark.parametrize("turn", [cv2.ROTATE_180, cv2.ROTATE_90_CLOCKWISE])
def test_photo_may_be_taken_from_any_side(reader, turn):
    assert reader.read(cv2.rotate(photo("side"), turn))[0] == TRUTH["side"]


def test_works_before_learning():
    squares, sure, _ = Reader().read(photo("side"))
    assert all(a == b for a, b, c in zip(squares, TRUTH["side"], sure) if c >= .9)


def test_says_which_markers_are_missing(reader):
    with pytest.raises(CannotRead, match="bottom right"):
        reader.read(photo("side")[:500])


def test_refuses_to_learn_from_the_wrong_photo():
    with pytest.raises(CannotRead, match="not look empty"):
        Reader().learn_board(photo("start"))
    with pytest.raises(CannotRead, match="apart"):
        Reader().learn_pieces(photo("empty"))


def test_colours_survive_a_restart(reader, tmp_path):
    reader.save(tmp_path / "c.json")
    assert Reader.load(tmp_path / "c.json").read(photo("side"))[0] == TRUTH["side"]
