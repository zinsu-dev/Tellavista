"""Campus maps for students: choose a university, then its map.

Any signed-in user may open any university's map (V1 behaviour): the picker
defaults to the student's own school but does not lock them to it. Not behind a
feature flag, like `GET /me/campus`: Campus is a utility of both paths.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.v1.domains.campus.schemas import (
    CampusCategoryListOut,
    CampusMapOut,
    CampusUniversityListOut,
)
from app.core.errors import ApiError
from app.db.session import get_db
from app.models.identity import User
from app.services.academia import campus_maps

router = APIRouter(prefix="/campus", tags=["campus"])


@router.get("/universities", response_model=CampusUniversityListOut)
def list_campus_universities(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict:
    return campus_maps.list_universities(db, user)


@router.get("/universities/{university_id}/map", response_model=CampusMapOut)
def get_campus_map(
    university_id: int,
    category: str | None = Query(default=None, max_length=30),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    university = campus_maps.find_university(db, university_id)
    if university is None:
        raise ApiError(404, "campus_map_not_found", "There is no campus map for that university.")
    return campus_maps.build_map(db, university, category)


@router.get("/categories", response_model=CampusCategoryListOut)
def list_campus_categories(_user: User = Depends(get_current_user)) -> dict:
    """The category taxonomy in display order, with labels and marker colours."""
    return {"categories": campus_maps.CATEGORIES}


__all__ = ["router"]
