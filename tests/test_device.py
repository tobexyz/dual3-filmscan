import hashlib
import shutil
import stat
import subprocess

import pytest

from filmscan import cli, device

IMAGE = device.SIGNATURE + bytes(range(256)) * 186   # 16 + 47616 = 47632
IMAGE = (IMAGE + b"\x55" * device.IMAGE_SIZE)[:device.IMAGE_SIZE]


@pytest.fixture(autouse=True)
def fake_md5(monkeypatch):
    """The real firmware must never be in the repo: use a synthetic image."""
    monkeypatch.setattr(device, "IMAGE_MD5", hashlib.md5(IMAGE).hexdigest())
    monkeypatch.setattr(device, "UPLOAD_MD5", hashlib.md5(IMAGE + b"1234").hexdigest())


def test_firmware_image_variants():
    assert device.firmware_image(IMAGE) == IMAGE
    assert device.firmware_image(IMAGE + b"1234") == IMAGE
    assert device.firmware_image(b"MZ" + bytes(100) + IMAGE + bytes(50)) == IMAGE
    assert device.firmware_image(IMAGE[:-1] + b"x") is None


def test_find_firmware_in_directory(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "other.dll").write_bytes(b"nothing")
    (tmp_path / "sub" / "Lib.dll").write_bytes(b"MZ" + IMAGE)
    found, img = device.find_firmware(tmp_path)
    assert found.name == "Lib.dll" and img == IMAGE
    (tmp_path / "sub" / "ds_dual3.bin").write_bytes(IMAGE)   # preferred, any case
    assert device.find_firmware(tmp_path)[0].name == "ds_dual3.bin"


def test_find_firmware_errors(tmp_path):
    (tmp_path / "x.bin").write_bytes(b"wrong")
    with pytest.raises(device.DeviceError, match="no firmware"):
        device.find_firmware(tmp_path)
    with pytest.raises(device.DeviceError, match="not found"):
        device.find_firmware(tmp_path / "missing")


def _fake_helper(tmp_path, body):
    h = tmp_path / "helper"
    h.write_text("#!/bin/sh\n" + body)
    h.chmod(h.stat().st_mode | stat.S_IEXEC)
    return h


def test_upload_passes_verified_image_to_helper(tmp_path, monkeypatch):
    # the fake helper copies its firmware argument (the temp file is removed afterwards)
    h = _fake_helper(tmp_path, 'for a; do last=$a; done; cp "$last" %s/got.bin; '
                               'echo "args: $*" | sed "s#/tmp[^ ]*#FILE#"\n' % tmp_path)
    monkeypatch.setattr(device, "build_helper", lambda name, log=None: h)
    src = tmp_path / "vendor.dll"
    src.write_bytes(b"junk" + IMAGE)
    lines = []
    device.upload_firmware(src, lines.append, force=True, save=tmp_path / "saved.bin")
    assert (tmp_path / "got.bin").read_bytes() == IMAGE
    assert (tmp_path / "saved.bin").read_bytes() == IMAGE
    assert any("--force" in m for m in lines) and any("MD5" in m for m in lines)


def test_helper_failure_is_an_error(tmp_path, monkeypatch):
    h = _fake_helper(tmp_path, 'echo "scanner 0686:400d not found"; exit 1\n')
    monkeypatch.setattr(device, "build_helper", lambda name, log=None: h)
    lines = []
    with pytest.raises(device.DeviceError, match="failed"):
        device.read_calibration(lines.append, "pfx")
    assert lines == ["scanner 0686:400d not found"]


def test_cli_firmware_and_calibrate(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(device, "upload_firmware", lambda *a: calls.append(("fw", a[0], a[2])))
    monkeypatch.setattr(device, "read_calibration", lambda log, prefix: calls.append(("cal", prefix)))
    assert cli.main(["firmware", str(tmp_path), "--force"]) == 0
    assert cli.main(["calibrate", "--save", "p"]) == 0
    assert calls == [("fw", tmp_path, True), ("cal", "p")]
    monkeypatch.setattr(device, "read_calibration", lambda *a: (_ for _ in ()).throw(
        device.DeviceError("boom")))
    assert cli.main(["calibrate"]) == 1
    assert "error: boom" in capsys.readouterr().err


@pytest.mark.skipif(not (shutil.which("cc") and subprocess.run(
    ["pkg-config", "--exists", "libusb-1.0"]).returncode == 0), reason="needs cc + libusb-1.0")
@pytest.mark.parametrize("name", ["dual3-fwload", "dual3-calibrate"])
def test_helpers_compile_and_report_missing_scanner(name, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    exe = device.build_helper(name)
    assert exe.is_file() and device.build_helper(name) == exe   # cached
    fw = tmp_path / "fw.bin"
    fw.write_bytes(bytes(device.IMAGE_SIZE))
    args = [str(exe)] + ([str(fw)] if name == "dual3-fwload" else [])
    res = subprocess.run(args, capture_output=True, text=True)
    assert res.returncode == 1 and "not found" in res.stderr
