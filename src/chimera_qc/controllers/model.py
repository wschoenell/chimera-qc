# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""SQLAlchemy models for the image quality-control database."""

import os

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    create_engine,
)
from sqlalchemy.orm import declarative_base, sessionmaker

Base = declarative_base()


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
    X_IMAGE = Column(Float, default=None)
    Y_IMAGE = Column(Float, default=None)
    XWIN_IMAGE = Column(Float, default=None)
    YWIN_IMAGE = Column(Float, default=None)
    ALPHA_J2000 = Column(Float, default=None)
    DELTA_J2000 = Column(Float, default=None)
    MAG_AUTO = Column(Float, default=None)
    FLUX_AUTO = Column(Float, default=None)
    BACKGROUND = Column(Float, default=None)
    FWHM_IMAGE = Column(Float, default=None)
    FLAGS = Column(Integer, default=None)
    CLASS_STAR = Column(Float, default=None)


def open_database(path):
    """Create the tables in the sqlite file at path if needed.

    Returns the engine and a session factory bound to it.
    """
    path = os.path.expanduser(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    engine = create_engine(f"sqlite:///{path}", echo=False)
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)
