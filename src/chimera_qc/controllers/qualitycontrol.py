# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""Controller that measures image quality (FWHM, background) on each readout."""

import datetime
import json
import math
import os
import tempfile
import threading
from collections import defaultdict

import numpy as np
from chimera.core.chimeraobject import ChimeraObject
from chimera.core.constants import SYSTEM_CONFIG_DIRECTORY
from chimera.interfaces.camera import CameraStatus
from chimera.util.image import Image, ImageUtil

from chimera_qc.controllers.model import ImageCatalog, ImageStatistics, open_database

PARAMETERS_LIST = [
    "NUMBER",
    "X_IMAGE",
    "Y_IMAGE",
    "XWIN_IMAGE",
    "YWIN_IMAGE",
    "ALPHA_J2000",
    "DELTA_J2000",
    "MAG_AUTO",
    "FLUX_AUTO",
    "BACKGROUND",
    "FWHM_IMAGE",
    "FLAGS",
    "CLASS_STAR",
]
INTEGER_COLUMNS = {"NUMBER", "FLAGS"}

# files SExtractor writes for each run; they go to a per-frame temp dir so
# concurrent readouts do not overwrite each other's in the working directory
SEX_SCRATCH_FILES = {
    "CATALOG_NAME": "qc.cat",
    "CONFIG_FILE": "qc.sex",
    "PARAMETERS_NAME": "qc.param",
    "FILTER_NAME": "qc.conv",
    "STARNNW_NAME": "qc.nnw",
    "CHECKIMAGE_NAME": "qc-check.fits",
}

SUMMARY_MINUTES = 30


def _utcnow():
    return datetime.datetime.now(datetime.UTC).replace(tzinfo=None)


def _is_number(value):
    # older versions stored numpy int64 as a BLOB, and NaN (read back as None)
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


class QualityControl(ChimeraObject):
    __config__ = {
        "camera": "/Camera/0",
        # sqlite file the statistics and star catalogs are written to
        "database": os.path.join(SYSTEM_CONFIG_DIRECTORY, "image_statistics.db"),
        "sex_params": None,  # json file, PARAMETERS_LIST is overridden
        # Maximum number of stars per image to store in the catalog
        # (will select brightest)
        "max_stars_catalog": 100,
    }

    def __init__(self):
        ChimeraObject.__init__(self)

        self.stats = {}
        self._sex_params = {}
        self._engine = None
        self._session = None
        self._camera = None
        self._callback = None
        self._bad_rows = set()

    def __start__(self):
        self.set_hz(1 / 10.0)

        sex_params = {}
        if self["sex_params"] is not None:
            with open(os.path.expanduser(self["sex_params"])) as fp:
                sex_params = json.load(fp)
        sex_params["PARAMETERS_LIST"] = list(PARAMETERS_LIST)
        self._sex_params = sex_params

        self._engine, self._session = open_database(self["database"])

        self._camera = self.get_proxy(self["camera"])
        self._callback = self.get_proxy()._camera_readout_complete_clbk
        self._camera.readout_complete += self._callback

    def __stop__(self):
        if self._callback is not None:
            try:
                self._camera.readout_complete -= self._callback
            except Exception:
                self.log.exception("Could not unsubscribe from readout_complete.")
            self._callback = None
        if self._engine is not None:
            self._engine.dispose()

    def _recent(self, minutes):
        """Rows newer than minutes ago, grouped by filter, oldest first."""
        since = _utcnow() - datetime.timedelta(minutes=minutes)
        with self._session() as session:
            rows = (
                session.query(ImageStatistics)
                .filter(ImageStatistics.date_obs > since)
                .order_by(ImageStatistics.date_obs)
                .all()
            )
        by_filter = defaultdict(list)
        for row in rows:
            by_filter[row.filter].append(row)
        return by_filter

    def _usable(self, row):
        if (
            _is_number(row.fwhm_avg)
            and _is_number(row.background)
            and _is_number(row.npts)
            and row.npts > 0
        ):
            return True
        if row.id not in self._bad_rows:
            self._bad_rows.add(row.id)
            self.log.warning(
                f"Ignoring unusable image_statistics row {row.id} ({row.filename}): "
                f"fwhm_avg={row.fwhm_avg!r} background={row.background!r} "
                f"npts={row.npts!r}"
            )
        return False

    def control(self):
        for filter_id, rows in self._recent(SUMMARY_MINUTES).items():
            rows = [row for row in rows if self._usable(row)]
            if not rows:
                continue
            weights = [row.npts for row in rows]
            stats = self.stats.setdefault(filter_id, {})
            stats["last_update"] = _utcnow()
            stats["fwhm_avg"] = float(
                np.average([row.fwhm_avg for row in rows], weights=weights)
            )
            stats["background_avg"] = float(
                np.average([row.background for row in rows], weights=weights)
            )
            stats["n_images"] = len(rows)
            self.log.debug(
                f"Image statistics for past {SUMMARY_MINUTES} minutes: "
                f"filter {filter_id}, n_images = {stats['n_images']}, "
                f"fwhm_avg = {stats['fwhm_avg']:3.2f}, "
                f"back_avg = {stats['background_avg']:3.2f}"
            )

        return True

    def image_statistics(self, minutes):
        """Per-filter frame statistics of the last minutes.

        Returns {filter: {"date_obs": [ISO 8601 UTC], "fwhm": [px],
        "background": [ADU]}} for the filters observed in that window.
        """
        ret = {}
        for filter_id, rows in self._recent(minutes).items():
            rows = [row for row in rows if self._usable(row)]
            if not rows:
                continue
            ret[filter_id] = dict(
                date_obs=[row.date_obs.isoformat() for row in rows],
                fwhm=[row.fwhm_avg for row in rows],
                background=[row.background for row in rows],
            )
        return ret

    def run_stats(self, image_url, status):
        if status != CameraStatus.OK or not image_url:
            self.log.debug(f"Readout {status}: no frame to measure.")
            return

        # the URL is "file://<path on the camera's machine>,<http url or None>"
        path = image_url.split(",")[0].removeprefix("file://")
        try:
            image = Image.from_url(image_url)
        except Exception as e:
            self.log.warning(f"{path}: cannot read the frame ({e}); skipped.")
            return
        if image is None:
            self.log.warning(
                f"{path}: frame is neither on this machine nor on an image server; "
                f"skipped."
            )
            return

        try:
            if not self._is_sky_frame(image):
                self.log.debug(f"Image {path} not good for statistics.")
                return
            with tempfile.TemporaryDirectory(prefix="chimera-qc-") as tmp:
                sources = self._extract(image, path, tmp)
            if sources:
                self._store(image, path, sources)
        finally:
            image.close()

    def _is_sky_frame(self, image):
        return (
            str(image.get("IMAGETYP", "")).strip().upper() == "OBJECT"
            and str(image.get("SHUTTER", "")).strip().upper() == "OPEN"
        )

    def _extract(self, image, path, tmp):
        frame = image
        if not os.path.exists(path):
            # opened over http, but SExtractor reads a file on disk
            copy = os.path.join(tmp, os.path.basename(image.filename))
            if not ImageUtil.download(image, out_file=copy):
                self.log.warning(f"{path}: could not download {image.http()}; skipped.")
                return None
            frame = Image.from_file(copy, mode="readonly")

        params = dict(self._sex_params)
        params.update(
            {key: os.path.join(tmp, name) for key, name in SEX_SCRATCH_FILES.items()}
        )
        try:
            sources = frame.extract(params=params)
        finally:
            if frame is not image:
                frame.close()
        if not sources:
            self.log.debug(f"{path}: no sources detected.")
        return sources

    def _date_obs(self, image, path):
        for key in ("DATE-OBS", "DATE"):
            if key not in image:
                continue
            try:
                date = datetime.datetime.fromisoformat(str(image[key]).strip())
            except ValueError:
                continue
            if date.tzinfo is not None:
                date = date.astimezone(datetime.UTC).replace(tzinfo=None)
            return date
        self.log.warning(f"{path}: no DATE-OBS or DATE card; using the current time.")
        return _utcnow()

    def _store(self, image, path, sources):
        stats = np.array([[data[key] for key in PARAMETERS_LIST] for data in sources])
        column = {key: i for i, key in enumerate(PARAMETERS_LIST)}
        fwhm = stats[:, column["FWHM_IMAGE"]]
        background = stats[:, column["BACKGROUND"]]
        mask = (stats[:, column["CLASS_STAR"]] > 0.8) & (stats[:, column["FLAGS"]] == 0)
        npts = int(mask.sum())
        if npts == 0:
            self.log.info(f"{path}: no unflagged point source; nothing stored.")
            return

        # numpy scalars are not sqlite types: int64 would be stored as a BLOB
        entry = ImageStatistics(
            date_obs=self._date_obs(image, path),
            filename=path,
            filter=str(image.get("FILTER", "CLEAR")).strip(),
            fwhm_avg=float(np.average(fwhm[mask])),
            fwhm_std=float(np.std(fwhm[mask])),
            background=float(np.average(background[mask])),
            npts=npts,
            exptime=float(image["EXPTIME"]) if "EXPTIME" in image else None,
        )
        # Todo: Solve astrometry
        limit = self["max_stars_catalog"]
        brightest = np.argsort(stats[:, column["MAG_AUTO"]])[:limit]
        with self._session() as session, session.begin():
            session.add(entry)
            session.flush()
            session.add_all(
                ImageCatalog(
                    image_statistics_id=entry.id,
                    **{
                        key: int(row[i]) if key in INTEGER_COLUMNS else float(row[i])
                        for key, i in column.items()
                    },
                )
                for row in stats[brightest]
            )

    def _run_stats_logged(self, image_url, status):
        # a bare thread would drop the traceback instead of logging it
        try:
            self.run_stats(image_url, status)
        except Exception:
            self.log.exception(f"Quality control of {image_url} failed.")

    def _camera_readout_complete_clbk(self, image_url, status):
        threading.Thread(
            target=self._run_stats_logged, args=(image_url, status), daemon=True
        ).start()
