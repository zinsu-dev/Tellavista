"""Sample data for LOCAL and DEV. Idempotent, and safe to re-run.

Creates: one fake university (Lagos Test University), a Science faculty, a Computer
Science department, two courses, two sample students and a few materials.

It NEVER reads production and never copies real data. It is invoked through the
guarded entrypoint `tools/seed_local.py` (which enforces the prod guard).
"""
from __future__ import annotations

from sqlalchemy import select

from academia.models import Course, Department, Faculty, Material, University
from app.db.base import Base
from app.db.session import SessionLocal, engine
from app.seed import all_language, campus_map, curriculum, futa, student_opportunities
from app.seed.gig_providers import seed_gig_providers
from app.seed.roles import seed_roles
from identity.models import User
from operations.access_models import ROLE_STUDENT, Role
from platform_policy.models import PlatformSettings
from platform_policy.services.settings import get_platform_settings

FAKE_DOMAIN = "example.test"


def run() -> dict[str, int]:
    """Create the sample data. Returns a count of what now exists."""
    # Skeleton convenience: ensure tables exist. In real environments schema is
    # managed by Alembic (`alembic upgrade head`).
    Base.metadata.create_all(engine)

    created = {"universities": 0, "faculties": 0, "departments": 0, "courses": 0,
               "students": 0, "materials": 0, "roles": 0, "platform_settings": 0,
               "skills": 0, "lessons": 0, "task_templates": 0, "learning_paths": 0,
               "assessments": 0, "practical_tasks": 0, "topics": 0,
               "curriculum_content": 0}

    with SessionLocal() as db:
        # Roles first: users.role_id references them.
        created["roles"] = seed_roles(db)
        # G1–G5: materialise the policy row so a local database shows NGN and the
        # documented guardrails instead of relying on a first-request default.
        created["platform_settings"] = 0 if db.get(PlatformSettings, 1) else 1
        get_platform_settings(db)
        student_role_id = db.scalar(select(Role.id).where(Role.code == ROLE_STUDENT))

        uni = db.scalar(select(University).where(University.name == "Lagos Test University"))
        if uni is None:
            uni = University(name="Lagos Test University", slug="lagos-test-university")
            db.add(uni)
            db.flush()
            created["universities"] += 1

        fac = db.scalar(select(Faculty).where(Faculty.university_id == uni.id, Faculty.name == "Science"))
        if fac is None:
            fac = Faculty(university_id=uni.id, name="Science")
            db.add(fac)
            db.flush()
            created["faculties"] += 1

        dept = db.scalar(
            select(Department).where(
                Department.faculty_id == fac.id, Department.name == "Computer Science"
            )
        )
        if dept is None:
            dept = Department(faculty_id=fac.id, name="Computer Science")
            db.add(dept)
            db.flush()
            created["departments"] += 1

        courses = [
            ("CSC213", "Data Structures & Algorithm Analysis", "200"),
            ("CSC315", "Operating Systems", "300"),
        ]
        for code, title, level in courses:
            exists = db.scalar(
                select(Course).where(
                    Course.department_id == dept.id, Course.code == code, Course.level == level
                )
            )
            if exists is None:
                course = Course(department_id=dept.id, code=code, title=title, level=level)
                db.add(course)
                db.flush()
                created["courses"] += 1
                for i in range(1, 3):
                    db.add(Material(
                        course_id=course.id,
                        title=f"{code} — Sample Material {i}",
                        file_url=None,
                        source="seed",
                    ))
                    created["materials"] += 1

        # F7: the AI Data Annotation curriculum, plus an AID301 course with
        # topics, readable material chunks and CBT questions so the Academia,
        # Ask and practice screens have real content in local/dev.
        seeded = curriculum.run(db, dept.id)
        created["skills"] += seeded["skills"]
        created["lessons"] += seeded["lessons"]
        created["task_templates"] += seeded["task_templates"]
        created["learning_paths"] += seeded["learning_paths"]
        created["assessments"] += seeded["assessments"]
        created["practical_tasks"] += seeded["practical_tasks"]
        created["topics"] += seeded["topics"]
        created["curriculum_content"] += seeded["materials_and_questions"]
        all_seeded = all_language.run(db)
        created["all_categories"] = all_seeded["categories"]
        created["all_skills"] = all_seeded["skills"]
        created["all_lessons"] = all_seeded["lessons"]
        created["all_task_templates"] = all_seeded["task_templates"]
        created["all_learning_paths"] = all_seeded["learning_paths"]
        created["all_assessments"] = all_seeded["assessments"]
        created["all_tracks"] = all_seeded["tracks"]
        created["courses"] += seeded["courses"]
        futa_seeded = futa.seed(db)
        created["futa_universities"] = futa_seeded["universities"]
        created["futa_faculties"] = futa_seeded["faculties"]
        created["futa_departments"] = futa_seeded["departments"]
        created["futa_courses"] = futa_seeded["courses"]
        # Discover: the reviewed, real listings (not fake data), so a local
        # database shows the same verified programmes production does.
        discover_seeded = student_opportunities.run(db)
        created["discover_created"] = discover_seeded["created"]
        created["discover_published"] = discover_seeded["published"]
        campus_seeded = campus_map.seed(db)
        created["campus_maps"] = campus_seeded["maps"]
        created["campus_locations"] = campus_seeded["locations"]
        # Gig providers: Nelavista (manual), Naijalancers (partner), Jobicy (off).
        created["gig_providers"] = len(seed_gig_providers(db))

        for i in range(1, 3):
            email = f"student{i}@{FAKE_DOMAIN}"
            if db.scalar(select(User).where(User.email == email)) is None:
                db.add(User(
                    email=email,
                    username=f"student{i}",
                    password_hash=None,          # auth not built yet -> requires reset (ADR-0009)
                    name=f"Sample Student {i}",
                    email_verified=True,
                    university=uni.name,
                    department=dept.name,
                    level="200",
                    role_id=student_role_id,
                ))
                created["students"] += 1

        db.commit()

    return created


if __name__ == "__main__":  # convenience; still guarded by tools/seed_local.py
    print(run())
