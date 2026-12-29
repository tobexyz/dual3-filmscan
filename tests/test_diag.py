from filmscan import diag, scan


def test_collect_writes_bundle(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    log = tmp_path / "run.log"
    log.write_text("backend debug\n")
    d = diag.collect("frame3", "Error during device I/O", log, None)
    assert d is not None and d.parent == tmp_path / "filmscan" / "diag"
    assert (d / "scan.log").read_text() == "backend debug\n"
    for n in ("dmesg.txt", "lsusb-t.txt", "usb-power.txt", "summary.txt"):
        assert (d / n).exists()
    assert "Error during device I/O" in (d / "summary.txt").read_text()


def test_failed_scan_reports_bundle(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    fake = tmp_path / "scanimage"
    fake.write_text("#!/bin/sh\necho 'scanimage: sane_read: Error during device I/O' >&2\nexit 1\n")
    fake.chmod(0o755)
    msgs = []
    try:
        scan.scan_frame(scan.ScanSettings(scanimage=str(fake)), 3, tmp_path / "o.pnm", msgs.append)
    except scan.ScanError:
        pass
    assert any("Diagnostic data saved to" in m for m in msgs)


def test_usbmon_note_reaches_summary(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("FILMSCAN_USBMON", "1")
    monkeypatch.setenv("PATH", str(tmp_path))          # no dumpcap/tcpdump/tshark
    mon = diag.UsbMon("avision:libusb:001:004").start()
    d = diag.collect("frame1", "x", None, None, mon.keep(), usbmon_note=mon.note)
    assert "none of dumpcap, tcpdump, tshark" in (d / "summary.txt").read_text()


def test_soft_init_reaches_scanimage_and_activity_log(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "d"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "c"))
    fake = tmp_path / "scanimage"
    fake.write_text("#!/bin/sh\necho \"env=$SANE_AVISION_DUAL3_SOFT_INIT\" >&2\nprintf 'P5\\n1 1\\n255\\n\\001'\n")
    fake.chmod(0o755)
    msgs = []
    scan.scan_frame(scan.ScanSettings(scanimage=str(fake), soft_init=True), 1,
                    tmp_path / "o.pnm", msgs.append)
    assert any("experiments active: SANE_AVISION_DUAL3_SOFT_INIT" in m for m in msgs)
    assert "env=1" in scan.latest_run_log().read_text()
    assert "frame 1: OK" in scan.activity_path().read_text()
