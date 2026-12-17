"""Declarative base and explicit model registry for runtime and Alembic."""

# Register feature models on the shared SQLAlchemy metadata for Alembic.
from academia import models as academia_models  # noqa: E402,F401
from app.db.model_base import Base as Base
from app.db.model_base import TimestampMixin as TimestampMixin
from app.worker import models as worker_models  # noqa: E402,F401
from campus import models as campus_models  # noqa: E402,F401
from communications import engagement_models as communications_engagement_models  # noqa: E402,F401
from communications import models as communications_models  # noqa: E402,F401
from discover import models as discover_models  # noqa: E402,F401
from gigs import models as gigs_models  # noqa: E402,F401
from identity import models as identity_models  # noqa: E402,F401
from money import models as money_models  # noqa: E402,F401
from operations import access_models as operations_access_models  # noqa: E402,F401
from operations import models as operations_models  # noqa: E402,F401
from opportunities import models as opportunities_models  # noqa: E402,F401
from platform_policy import models as platform_policy_models  # noqa: E402,F401
from skills import models as skills_models  # noqa: E402,F401
from talent import models as talent_models  # noqa: E402,F401
from talent_requests import models as talent_requests_models  # noqa: E402,F401
from verification import models as verification_models  # noqa: E402,F401
from work import models as work_models  # noqa: E402,F401
from work import quality_models as work_quality_models  # noqa: E402,F401
