"""Campus map response models. Coordinates are decimal degrees (floats)."""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class CampusUniversitySummaryOut(BaseModel):
    id: int
    name: str
    short_name: str | None = None
    # True when there is something to draw: a map view or at least one located point.
    has_map: bool
    location_count: int


class CampusUniversityListOut(BaseModel):
    universities: list[CampusUniversitySummaryOut]
    # The student's own university when it is in the list, else null.
    default_university_id: int | None = None


class CampusMapUniversityOut(BaseModel):
    id: int
    name: str


class CampusMapBoundsOut(BaseModel):
    south: float
    west: float
    north: float
    east: float


class CampusMapViewOut(BaseModel):
    center_lat: float
    center_lng: float
    zoom: int
    bounds: CampusMapBoundsOut | None = None
    tile_attribution: str


class CampusMapLocationOut(BaseModel):
    id: int
    title: str
    category: str
    body: str | None = None
    latitude: float | None = None
    longitude: float | None = None


class CampusMapOut(BaseModel):
    university: CampusMapUniversityOut
    map: CampusMapViewOut | None = None
    categories: list[str]
    locations: list[CampusMapLocationOut]


class CampusCategoryOut(BaseModel):
    key: str
    label: str
    color: str


class CampusCategoryListOut(BaseModel):
    categories: list[CampusCategoryOut]


class CampusMapConfigOut(BaseModel):
    university_id: int
    university_name: str
    center_lat: float
    center_lng: float
    zoom: int
    bounds: CampusMapBoundsOut | None = None
    updated_at: datetime | None = None


class CampusMapConfigListOut(BaseModel):
    maps: list[CampusMapConfigOut]


__all__ = [
    "CampusCategoryListOut",
    "CampusCategoryOut",
    "CampusMapBoundsOut",
    "CampusMapConfigListOut",
    "CampusMapConfigOut",
    "CampusMapLocationOut",
    "CampusMapOut",
    "CampusMapUniversityOut",
    "CampusMapViewOut",
    "CampusUniversityListOut",
    "CampusUniversitySummaryOut",
]
