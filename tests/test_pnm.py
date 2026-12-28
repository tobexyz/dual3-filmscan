import numpy as np
import pytest

from filmscan.pnm import PnmError, parse_pnm, read_pnm, write_pnm


@pytest.mark.parametrize("dtype,maxv", [(np.uint8, 255), (np.uint16, 65535)])
def test_roundtrip_colour(tmp_path, dtype, maxv):
    rng = np.random.default_rng(1)
    a = rng.integers(0, maxv + 1, (5, 7, 3)).astype(dtype)
    write_pnm(tmp_path / "a.pnm", a)
    b = read_pnm(tmp_path / "a.pnm")
    assert b.dtype == dtype and np.array_equal(a, b)


def test_grey_and_header_comment():
    data = b"P5\n# made by scanimage\n2 2\n255\n" + bytes([1, 2, 3, 4])
    assert parse_pnm(data).tolist() == [[1, 2], [3, 4]]


def test_16bit_is_big_endian():
    data = b"P5\n1 1\n65535\n" + bytes([0x12, 0x34])
    assert parse_pnm(data)[0, 0] == 0x1234


def test_truncated_raster_rejected():
    with pytest.raises(PnmError):
        parse_pnm(b"P6\n2 2\n255\n" + bytes(5))


def test_not_pnm_rejected():
    with pytest.raises(PnmError):
        parse_pnm(b"\x89PNG....")
