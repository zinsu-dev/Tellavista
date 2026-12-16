"""Exercise the managed-work pilot across verification, delivery, and payout.

The FastAPI test client uses throwaway SQLite. The manual payout adapter
records a simulated payment and never calls a bank or payment provider.
"""
from __future__ import annotations

import pytest
from factories import (
    make_opportunity,
    make_ops,
    make_project,
    make_reviewer,
    make_skill,
    make_template,
    make_user,
    unique,
)
from sqlalchemy import func, select

from app.core.errors import ApiError
from app.core.security import create_access_token
from app.models.ledger import EarningLine, LedgerTransaction
from app.models.skills import STATUS_PUBLISHED
from app.models.verification import Assessment, AssessmentTask
from app.services.matching import engine
from app.services.money import ledger, payouts, reconcile
from app.services.platform import settings as policy
from app.services.work import cohorts, delivery, quality


def test_assessment_to_one_settled_managed_earning(api) -> None:
    client, db = api
    student = make_user(db)
    outsider = make_user(db)
    ops = make_ops(db)
    reviewer = make_reviewer(db)
    headers = {"Authorization": f"Bearer {create_access_token(student.id, student.role.code)}"}
    skill = make_skill(db)
    template = make_template(db, skill)
    opportunity = make_opportunity(
        db, ops, currency="USD", rate_minor=1_000,
        requirements=[{"kind": "skill", "skill_id": skill.id, "is_mandatory": True}],
    )
    assert not engine.evaluate(db, student, opportunity)["eligible"]

    assessment = Assessment(
        skill_id=skill.id, slug=unique("pilot"), title="Annotation pilot",
        status=STATUS_PUBLISHED, pass_threshold=80, max_attempts=2, task_count=1,
    )
    db.add(assessment)
    db.flush()
    task = AssessmentTask(
        assessment_id=assessment.id, ordinal=1, template_id=template.id,
        payload={"text": "Good work"}, expected_answer={"key": "positive"},
    )
    db.add(task)
    db.flush()
    sitting = client.post(f"/v1/verification/assessments/{assessment.slug}/start", headers=headers)
    assert sitting.status_code == 200, sitting.text
    graded = client.post(
        f"/v1/verification/attempts/{sitting.json()['attempt_id']}/submit",
        headers=headers, json={"answers": {str(task.id): {"key": "positive"}}},
    )
    assert graded.status_code == 200, graded.text
    assert graded.json()["verification_status"] == "verified"
    assert engine.evaluate(db, student, opportunity)["eligible"]
    assert not engine.evaluate(db, outsider, opportunity)["eligible"]

    project = make_project(db, ops, opportunity)
    ledger.fund_project(db, ops, project=project, total_minor=10_000)
    cohort = cohorts.create_cohort(db, ops, project=project, name="Pilot", capacity=1)
    cohorts.invite(db, ops, cohort=cohort, user_ids=[student.id])
    with pytest.raises(ApiError) as blocked:
        cohorts.respond_invite(db, student, cohort.id, accept=True)
    assert blocked.value.code == "not_eligible_for_work"

    updated = client.patch("/v1/me", headers=headers, json={"date_of_birth": "2000-01-01"})
    assert updated.status_code == 200, updated.text
    consent = client.post(
        "/v1/me/consents", headers=headers,
        json={
            "kind": "contributor_terms",
            "document_version": policy.get_platform_settings(db).contributor_terms_version,
        },
    )
    assert consent.status_code == 201, consent.text
    cohorts.respond_invite(db, student, cohort.id, accept=True)
    assignment = cohorts.assign_task(
        db, ops, project=project, user_id=student.id,
        title="Label the sample", template_id=template.id, cohort_id=cohort.id,
    )
    submission, created = delivery.submit_work(
        db, student, assignment_id=assignment.id,
        payload={"label": "positive"}, client_key="pilot-label",
    )
    replay, replay_created = delivery.submit_work(
        db, student, assignment_id=assignment.id,
        payload={"label": "positive"}, client_key="pilot-label",
    )
    assert created and not replay_created and replay.id == submission.id
    assert ledger.my_earnings(db, student)["lines"] == []

    quality.review_submission(db, reviewer, submission_id=submission.id, verdict="approved", score=100)
    earning = db.scalars(select(EarningLine)).one()
    assert earning.amount_minor == 1_000
    assert not ledger.my_earnings(db, student)["lines"][0]["paid"]

    batch = payouts.create_batch(db, ops, project=project, provider="manual")
    payouts.approve_batch(db, ops, batch)
    payouts.pay_batch(db, ops, batch)
    payouts.pay_batch(db, ops, batch)
    assert batch.status == "paid"
    assert db.scalar(
        select(func.count()).select_from(LedgerTransaction).where(LedgerTransaction.kind == "payout")
    ) == 1
    earnings = client.get("/v1/money/earnings", headers=headers)
    assert earnings.status_code == 200, earnings.text
    line, = earnings.json()["lines"]
    assert line["submission_id"] == submission.id and line["paid"]
    assert earnings.json()["totals"] == [{"currency": "USD", "amount_minor": 1_000}]
    assert ledger.my_earnings(db, outsider)["lines"] == []
    assert reconcile.project_report(db, project)["balanced"]
