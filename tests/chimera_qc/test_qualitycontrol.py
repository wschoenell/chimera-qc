# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""QualityControl against core's FakeCamera and FakeFilterWheel on synthetic star fields."""

import datetime
import functools
import http.server
import logging
import random
import sqlite3
import threading
import time
from contextlib import closing

import numpy as np
import pytest
from astropy.config import set_temp_cache
from astropy.io import fits
from chimera.core.bus import Bus
from chimera.core.manager import Manager
from chimera.core.site import Site
from chimera.instruments.fakecamera import FakeCamera
from chimera.instruments.fakefilterwheel import FakeFilterWheel
from chimera.interfaces.camera import CameraStatus
from chimera.util.sextractor import SExtractor, SExtractorError

from chimera_qc.controllers.qualitycontrol import QualityControl


def _has_sextractor():
    try:
        SExtractor().setup()
    except SExtractorError:
        return False
    return True


needs_sextractor = pytest.mark.skipif(
    not _has_sextractor(), reason="no sex/sextractor/source-extractor binary"
)

FWHM = 3.0


def star_field(shape, fwhm=FWHM, n=40, seed=1):
    rng = np.random.default_rng(seed)
    ny, nx = shape
    y, x = np.mgrid[:ny, :nx]
    pix = 1000 + rng.normal(0, 10, shape)
    sigma = fwhm / 2.355
    for _ in range(n):
        cx, cy = rng.uniform(20, nx - 20), rng.uniform(20, ny - 20)
        flux = rng.uniform(2e4, 2e5)
        pix += (
            flux
            / (2 * np.pi * sigma**2)
            * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * sigma**2))
        )
    return pix


def write_frame(path, fwhm=FWHM, **cards):
    header = fits.Header()
    header["IMAGETYP"] = "OBJECT"
    header["SHUTTER"] = "OPEN"
    header["EXPTIME"] = 1.0
    header["DATE-OBS"] = datetime.datetime.now(datetime.UTC).strftime(
        "%Y-%m-%dT%H:%M:%S.%f"
    )
    header["FILTER"] = "V"
    for key, value in cards.items():
        if value is None:
            del header[key]
        else:
            header[key] = value
    pix = star_field((256, 256), fwhm=fwhm).astype(np.float32)
    fits.PrimaryHDU(pix, header).writeto(path)
    return path


class StarCamera(FakeCamera):
    """FakeCamera whose sky frames are a field of Gaussian stars."""

    def make_flat(self, shape, dtype):
        return star_field(shape).astype(dtype)


@pytest.fixture
def chimera_log(caplog):
    # chimera's logger does not propagate to the root logger caplog listens on
    logger = logging.getLogger("chimera")
    logger.addHandler(caplog.handler)
    caplog.set_level(logging.DEBUG, logger="chimera")
    yield caplog
    logger.removeHandler(caplog.handler)


@pytest.fixture
def manager(chimera_log):
    bus = Bus(f"tcp://127.0.0.1:{random.randint(20000, 60000)}")
    bus_thread = threading.Thread(target=bus.run_forever, daemon=True)
    bus_thread.start()
    assert bus._bus_started.wait(5)
    manager = Manager(bus, site=Site())
    yield manager
    manager.shutdown()
    bus.shutdown()
    bus_thread.join(timeout=10)


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture
def image_server(tmp_path):
    served = tmp_path / "served"
    served.mkdir()
    handler = functools.partial(QuietHandler, directory=str(served))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield served, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    # a service started from / cannot write to its working directory, which is
    # where SExtractor and ImageUtil.download put their files by default
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    cwd.chmod(0o555)
    monkeypatch.chdir(cwd)
    yield cwd
    cwd.chmod(0o755)


def start(manager, tmp_path, camera=StarCamera, **config):
    manager.add_class(camera, "fake")
    manager.add_class(FakeFilterWheel, "fake", {"filters": ["B", "V", "R"]})
    manager.add_class(
        QualityControl,
        "qc",
        {"camera": f"/{camera.__name__}/fake", "database": str(tmp_path / "qc.db")}
        | config,
    )
    return manager.get_proxy("/QualityControl/qc")


def instance(manager):
    return manager.resources.get("/QualityControl/qc").instance


def query(tmp_path, sql):
    with closing(sqlite3.connect(tmp_path / "qc.db")) as db:
        return db.execute(sql).fetchall()


def wait_for(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def test_starts_with_a_camera_without_get_filters(manager, tmp_path):
    # core cameras have no get_filters(); only the filter wheel does
    assert not hasattr(FakeCamera, "get_filters")
    qc = start(manager, tmp_path, camera=FakeCamera)
    assert qc.image_statistics(60) == {}
    assert (tmp_path / "qc.db").exists()


@needs_sextractor
def test_readout_is_measured_and_stored_as_numbers(manager, tmp_path, workdir):
    qc = start(manager, tmp_path, max_stars_catalog=10)
    manager.get_proxy("/FakeFilterWheel/fake").set_filter("R")
    manager.get_proxy("/StarCamera/fake").expose(
        exptime=0.1,
        filename=str(tmp_path / "frame.fits"),
        type="OBJECT",
        shutter="OPEN",
        wait_dome=False,
    )
    count = "SELECT count(*) FROM image_statistics"
    assert wait_for(lambda: query(tmp_path, count) == [(1,)])

    [(npts_type, fwhm_type, back_type, exptime_type, npts, fwhm)] = query(
        tmp_path,
        "SELECT typeof(npts), typeof(fwhm_avg), typeof(background), "
        "typeof(exptime), npts, fwhm_avg FROM image_statistics",
    )
    assert (npts_type, fwhm_type, back_type, exptime_type) == (
        "integer",
        "real",
        "real",
        "real",
    )
    assert npts > 10
    assert fwhm == pytest.approx(FWHM, abs=0.5)
    assert query(
        tmp_path,
        "SELECT DISTINCT typeof(NUMBER), typeof(X_IMAGE), typeof(FLAGS), "
        "typeof(CLASS_STAR) FROM image_catalog",
    ) == [("integer", "real", "integer", "real")]
    assert query(tmp_path, "SELECT count(*) FROM image_catalog") == [(10,)]

    stats = qc.image_statistics(60)["R"]
    assert len(stats["date_obs"]) == 1
    datetime.datetime.fromisoformat(stats["date_obs"][0])
    assert stats["fwhm"] == [pytest.approx(fwhm)]
    assert stats["background"][0] == pytest.approx(1000, rel=0.05)


def insert_rows(tmp_path, rows):
    """(filename, fwhm_avg, background, npts) rows in filter R, five minutes old."""
    recent = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=5)
    recent = recent.strftime("%Y-%m-%d %H:%M:%S.%f")
    with closing(sqlite3.connect(tmp_path / "qc.db")) as db, db:
        db.executemany(
            "INSERT INTO image_statistics "
            "(filename, filter, date_obs, fwhm_avg, background, npts) "
            "VALUES (?, 'R', ?, ?, ?, ?)",
            [(name, recent, fwhm, back, npts) for name, fwhm, back, npts in rows],
        )


# what an int64 npts became in sqlite, and a frame where no star passed the mask
BAD_ROWS = [
    ("blob.fits", 9.0, 900.0, np.int64(35).tobytes()),
    ("nan.fits", float("nan"), float("nan"), 0),
]


def test_control_keeps_running_after_a_bad_row(manager, tmp_path, chimera_log):
    start(manager, tmp_path, camera=FakeCamera)
    insert_rows(tmp_path, [("good.fits", 3.0, 1000.0, 20)] + BAD_ROWS)

    qc = instance(manager)
    assert qc.control() is True
    warned = chimera_log.text.count("Ignoring unusable image_statistics row")
    assert "(blob.fits)" in chimera_log.text
    assert "(nan.fits)" in chimera_log.text
    for _ in range(2):
        assert qc.control() is True
    assert qc.stats["R"]["fwhm_avg"] == 3.0
    assert qc.stats["R"]["background_avg"] == 1000.0
    assert qc.stats["R"]["n_images"] == 1
    # warned once per row, not on every cycle
    assert chimera_log.text.count("Ignoring unusable image_statistics row") == warned

    stats = manager.get_proxy("/QualityControl/qc").image_statistics(60)
    assert stats["R"]["fwhm"] == [3.0]


def test_control_loop_starts_over_a_bad_row(manager, tmp_path, chimera_log):
    # a database left with bad rows by an earlier version, then a restart
    start(manager, tmp_path, camera=FakeCamera)
    manager.stop("/QualityControl/qc")
    insert_rows(tmp_path, [("good.fits", 3.0, 1000.0, 20)] + BAD_ROWS)
    manager.start("/QualityControl/qc")

    # the Manager's loop runs control() as soon as the object starts
    qc = instance(manager)
    assert wait_for(lambda: "R" in qc.stats, timeout=5)
    assert qc.stats["R"]["fwhm_avg"] == 3.0
    assert "control() raised" not in chimera_log.text


def test_aborted_readout_is_ignored(manager, tmp_path, chimera_log):
    proxy = start(manager, tmp_path, camera=FakeCamera)
    ignored = "Readout ABORTED: no frame to measure"
    # what FakeCamera publishes when an exposure is aborted
    instance(manager).run_stats(None, CameraStatus.ABORTED)
    logged = chimera_log.text.count(ignored)
    assert logged
    # and the same through the bus, as the camera's event delivers it
    proxy._camera_readout_complete_clbk(None, CameraStatus.ABORTED)
    assert wait_for(lambda: chimera_log.text.count(ignored) > logged, timeout=5)
    assert "failed" not in chimera_log.text
    assert query(tmp_path, "SELECT count(*) FROM image_statistics") == [(0,)]


@needs_sextractor
def test_remote_frame_is_downloaded_and_measured(
    manager, tmp_path, image_server, workdir
):
    served, base_url = image_server
    write_frame(served / "stars.fits")
    # the camera saved the frame on another machine that runs an image server
    url = f"file:///camera-host/frames/stars.fits,{base_url}/stars.fits"
    proxy = start(manager, tmp_path, camera=FakeCamera)
    cache = tmp_path / "astropy-cache"
    cache.mkdir()
    with set_temp_cache(cache):
        instance(manager).run_stats(url, CameraStatus.OK)

    stats = proxy.image_statistics(60)
    assert list(stats) == ["V"]
    assert stats["V"]["fwhm"] == [pytest.approx(FWHM, abs=0.5)]
    assert query(tmp_path, "SELECT filename FROM image_statistics") == [
        ("/camera-host/frames/stars.fits",)
    ]


@pytest.mark.parametrize(
    "where, message",
    [
        ("nowhere", "neither on this machine nor on an image server"),
        ("missing-on-server", "cannot read the frame"),
        ("not-fits", "cannot read the frame"),
    ],
)
def test_unavailable_frame_is_skipped(
    manager, tmp_path, image_server, chimera_log, where, message
):
    _, base_url = image_server
    not_fits = tmp_path / "not-fits.fits"
    not_fits.write_text("not a FITS file")
    url = {
        "nowhere": "file:///camera-host/frames/x.fits,None",
        "missing-on-server": f"file:///camera-host/frames/x.fits,{base_url}/x.fits",
        "not-fits": f"file://{not_fits},None",
    }[where]
    start(manager, tmp_path, camera=FakeCamera)
    instance(manager).run_stats(url, CameraStatus.OK)
    assert message in chimera_log.text
    assert "skipped" in chimera_log.text
    assert query(tmp_path, "SELECT count(*) FROM image_statistics") == [(0,)]


@needs_sextractor
def test_frame_without_date_obs_uses_date(manager, tmp_path, workdir):
    frame = write_frame(
        tmp_path / "frame.fits", **{"DATE-OBS": None, "DATE": "2026-01-02T03:04:05"}
    )
    start(manager, tmp_path, camera=FakeCamera)
    instance(manager).run_stats(f"file://{frame},None", CameraStatus.OK)
    assert query(tmp_path, "SELECT date_obs FROM image_statistics") == [
        ("2026-01-02 03:04:05.000000",)
    ]


@needs_sextractor
def test_frame_without_point_sources_stores_nothing(
    manager, tmp_path, workdir, chimera_log
):
    # only extended blobs: no source passes CLASS_STAR > 0.8
    frame = write_frame(tmp_path / "blobs.fits", fwhm=15.0)
    start(manager, tmp_path, camera=FakeCamera)
    instance(manager).run_stats(f"file://{frame},None", CameraStatus.OK)
    assert "no unflagged point source" in chimera_log.text
    assert query(tmp_path, "SELECT count(*) FROM image_statistics") == [(0,)]


@needs_sextractor
def test_stopped_controller_measures_nothing(manager, tmp_path, workdir):
    start(manager, tmp_path)
    manager.stop("/QualityControl/qc")
    manager.get_proxy("/StarCamera/fake").expose(
        exptime=0.1,
        filename=str(tmp_path / "late.fits"),
        type="OBJECT",
        wait_dome=False,
    )
    time.sleep(3)
    assert query(tmp_path, "SELECT count(*) FROM image_statistics") == [(0,)]
