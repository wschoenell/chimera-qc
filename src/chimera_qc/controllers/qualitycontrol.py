# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""Controller that measures image quality (FWHM, background) on each readout."""

import datetime
import json
import os
import threading
from tempfile import mktemp

import numpy as np
from chimera.core.chimeraobject import ChimeraObject
from chimera.interfaces.camera import CameraStatus
from chimera.util.image import Image, ImageUtil

from chimera_qc.controllers.model import ImageCatalog, ImageStatistics, Session


class QualityControl(ChimeraObject):
    __config__ = {
        "camera": "/Camera/0",
        "scheduler": "/Scheduler/0",
        "sex_params": None,  # json file, PARAMETERS_LIST is overridden
        # Maximum number of stars per image to store in the catalog
        # (will select brightest)
        "max_stars_catalog": 100,
    }

    def __init__(self):
        ChimeraObject.__init__(self)

        self.filters = []
        self.stats = {}
        self._sex_params = {}

    def _get_cam(self):
        return self.get_proxy(self["camera"])

    def get_sched(self):
        return self.get_proxy(self["scheduler"])

    def __start__(self):
        self.set_hz(1 / 10.0)

        # Load SExtractor params
        if self["sex_params"] is not None:
            with open(os.path.expanduser(self["sex_params"])) as fp:
                self._sex_params = json.load(fp)
        else:
            self._sex_params = {}

        self._sex_params["PARAMETERS_LIST"] = [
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

        self.filters = self._get_cam().get_filters()
        self._get_cam().readout_complete += (
            self.get_proxy()._camera_readout_complete_clbk
        )
        self.stats = {f: {} for f in self.filters}

    def control(self):
        session = Session()
        for filter_id in self.filters:
            stats = session.query(ImageStatistics).filter(
                ImageStatistics.filter == filter_id,
                ImageStatistics.date_obs
                > (
                    datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
                    - datetime.timedelta(minutes=30)
                ),
            )

            if stats.count() > 0:
                self.stats[filter_id]["last_update"] = datetime.datetime.now(
                    datetime.UTC
                ).replace(tzinfo=None)
                self.stats[filter_id]["fwhm_avg"] = np.average(
                    np.array([e.fwhm_avg for e in stats]),
                    weights=np.array([e.npts for e in stats]),
                )
                self.stats[filter_id]["background_avg"] = np.average(
                    np.array([e.background for e in stats]),
                    weights=np.array([e.npts for e in stats]),
                )
                self.stats[filter_id]["n_images"] = stats.count()
                self.log.debug(
                    f"Image statistics for past 30 minutes: filter {filter_id}, "
                    f"n_images = {self.stats[filter_id]['n_images']}, "
                    f"fwhm_avg = {self.stats[filter_id]['fwhm_avg']:3.2f}, "
                    f"back_avg = {self.stats[filter_id]['background_avg']:3.2f}"
                )

            session.commit()

        return True

    def image_statistics(self, minutes):
        session = Session()
        ret = dict()
        for filter_id in self.filters:
            stats = session.query(ImageStatistics).filter(
                ImageStatistics.filter == filter_id,
                ImageStatistics.date_obs
                > (
                    datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
                    - datetime.timedelta(minutes=minutes)
                ),
            )
            ret[filter_id] = dict(
                date_obs=[e.date_obs for e in stats],
                fwhm=[e.fwhm_avg for e in stats],
                background=[e.background for e in stats],
            )
        session.commit()
        return ret

    def run_stats(self, image_url, status):
        image = Image.from_url(image_url)

        if (
            status == CameraStatus.OK
            and image["IMAGETYP"].upper().rstrip() == "OBJECT"
            and image["SHUTTER"].upper().rstrip() == "OPEN"
        ):
            self.log.debug(f"{image.filename} [status:{status}]@[{image.http()}]")

            # If image is on a remote server, download it.
            if not os.path.exists(image.filename):
                if not ImageUtil.download(image):
                    self.log.error(
                        f"Error downloading image {image.filename} from {image.http()}"
                    )
                    return

            p = self._sex_params
            p.update({"CATALOG_NAME": mktemp()})
            extract = image.extract(params=p)

            if len(extract) > 0:  # Only go ahead if at least one object was detected
                stats = np.array(
                    [
                        [
                            data["NUMBER"],
                            data["X_IMAGE"],
                            data["Y_IMAGE"],
                            data["XWIN_IMAGE"],
                            data["YWIN_IMAGE"],
                            data["ALPHA_J2000"],
                            data["DELTA_J2000"],
                            data["MAG_AUTO"],
                            data["FLUX_AUTO"],
                            data["BACKGROUND"],
                            data["FWHM_IMAGE"],
                            data["FLAGS"],
                            data["CLASS_STAR"],
                        ]
                        for data in extract
                    ]
                )

                mask = np.bitwise_and(stats[:, 12] > 0.8, stats[:, 11] == 0)
                fff = "CLEAR"
                if "FILTER" in image.keys():
                    fff = image["FILTER"]
                session = Session()
                try:
                    log = ImageStatistics(
                        date_obs=datetime.datetime.strptime(
                            image["DATE-OBS"], "%Y-%m-%dT%H:%M:%S.%f"
                        ),
                        filename=image.filename,
                        filter=fff,
                        fwhm_avg=np.average(stats[:, 10][mask]),
                        fwhm_std=np.std(stats[:, 10][mask]),
                        background=np.average(stats[:, 9][mask]),
                        npts=mask.sum(),
                        exptime=image["EXPTIME"],
                    )
                    session.add(log)
                    session.flush()
                    session.refresh(log)
                    # Now add stars to the star catalog
                    # Todo: Solve astrometry
                    cat = []
                    mag_sort = np.argsort(stats[:, 7])[: self["max_stars_catalog"]]
                    for data in stats[mag_sort]:
                        cat.append(
                            ImageCatalog(
                                image_statistics_id=log.id,
                                NUMBER=data[0],
                                X_IMAGE=data[1],
                                Y_IMAGE=data[2],
                                XWIN_IMAGE=data[3],
                                YWIN_IMAGE=data[4],
                                ALPHA_J2000=data[5],
                                DELTA_J2000=data[6],
                                MAG_AUTO=data[7],
                                FLUX_AUTO=data[8],
                                BACKGROUND=data[9],
                                FWHM_IMAGE=data[10],
                                FLAGS=data[11],
                                CLASS_STAR=data[12],
                            )
                        )
                    session.add_all(cat)
                finally:
                    session.commit()
        else:
            self.log.debug(
                f"Image {image.filename} not good for statistics. "
                f"[status:{status}]@[{image.http()}]"
            )

    def _camera_readout_complete_clbk(self, image_url, status):
        p = threading.Thread(target=self.run_stats, args=(image_url, status))
        p.start()

    def __stop__(self):
        pass
