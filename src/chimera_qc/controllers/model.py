# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""SQLAlchemy models for the image quality-control database."""

import os

from chimera.core.constants import SYSTEM_CONFIG_DIRECTORY
from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    create_engine,
)
from sqlalchemy.orm import declarative_base, sessionmaker

DB_FILE = os.path.join(SYSTEM_CONFIG_DIRECTORY, "image_statistics.db")
engine = create_engine(f"sqlite:///{DB_FILE}", echo=False)
metadata = MetaData()

Session = sessionmaker(bind=engine)
Base = declarative_base(metadata=metadata)


class ImageStatistics(Base):
    __tablename__ = "image_statistics"

    id = Column(Integer, primary_key=True)
    filename = Column(String, default="")
    filter = Column(String, default="")
    exptime = Column(Float, default=None)
    date_obs = Column(DateTime, default=None)
    fwhm_avg = Column(Float, default=None)
    fwhm_std = Column(Float, default=None)
    background = Column(Float, default=None)
    npts = Column(Integer, default=None)


class ImageCatalog(Base):
    __tablename__ = "image_catalog"

    id = Column(Integer, primary_key=True)
    image_statistics_id = Column(Integer, ForeignKey("image_statistics.id"), default=-1)
    NUMBER = Column(Integer, default=None)
    X_IMAGE = Column(Integer, default=None)
    Y_IMAGE = Column(Integer, default=None)
    XWIN_IMAGE = Column(Integer, default=None)
    YWIN_IMAGE = Column(Integer, default=None)
    ALPHA_J2000 = Column(Float, default=None)
    DELTA_J2000 = Column(Float, default=None)
    MAG_AUTO = Column(Float, default=None)
    FLUX_AUTO = Column(Float, default=None)
    BACKGROUND = Column(Float, default=None)
    FWHM_IMAGE = Column(Float, default=None)
    FLAGS = Column(Integer, default=None)
    CLASS_STAR = Column(Integer, default=None)


metadata.create_all(engine)
