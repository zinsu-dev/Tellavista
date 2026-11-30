"""Example resource — shows the React <-> FastAPI pattern. Replace with your domain."""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(prefix="/items", tags=["items"])


class ItemIn(BaseModel):
    name: str
    description: str = ""


class ItemOut(ItemIn):
    id: int


_DB: list[ItemOut] = [ItemOut(id=1, name="Hello from FastAPI", description="Wire this to your React list.")]


@router.get("", response_model=list[ItemOut])
def list_items() -> list[ItemOut]:
    return _DB


@router.post("", response_model=ItemOut, status_code=201)
def create_item(payload: ItemIn) -> ItemOut:
    item = ItemOut(id=len(_DB) + 1, name=payload.name, description=payload.description)
    _DB.append(item)
    return item
