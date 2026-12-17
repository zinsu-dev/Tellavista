"""The feature layout must not break the existing API and persistence wiring."""

from collections.abc import Iterator
from typing import Any

from app.db.base import Base
from app.main import app


def _schema_refs(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "$ref" and isinstance(child, str) and child.startswith("#/components/schemas/"):
                yield child.rsplit("/", 1)[-1]
            else:
                yield from _schema_refs(child)
    elif isinstance(value, list):
        for child in value:
            yield from _schema_refs(child)


def test_published_schema_ids_survive_module_moves() -> None:
    document = app.openapi()
    schemas = document["components"]["schemas"]
    refs = set(_schema_refs(document))
    assert refs <= set(schemas)
    assert {
        "app__api__v1__domains__identity__schemas__PathIn",
        "app__api__v1__domains__skills__content_routes__PathIn",
        "app__api__v1__domains__verification__schemas__ReviewOut",
        "app__api__v1__domains__work__schemas__ReviewOut",
    } <= refs


def test_feature_models_share_alembic_metadata() -> None:
    from academia.models import Course
    from campus.models import CampusMap
    from identity.models import User
    from operations.models import ImportRun
    from opportunities.models import Opportunity

    models = (Course, CampusMap, User, ImportRun, Opportunity)
    for model in models:
        assert Base.metadata.tables[model.__tablename__] is model.__table__
