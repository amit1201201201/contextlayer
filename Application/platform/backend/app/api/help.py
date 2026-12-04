"""/platform/v1/help — the console's Help & Support entries.

READING IS FOR ANY SIGNED-IN USER; WRITING IS FOR THE OPERATOR. That split is
the point of the module. AgentCore gates both halves on the `add_faq`
permission, which means a developer who cannot edit the FAQ also cannot read
it — a help page nobody can open. Here `current_principal` guards the read and
`require_operator` guards every write.

`app` is three-valued: 'platform' for answers true of both products, or the
name of one product. The page filters on it, so a Helix operator is not shown
AgentCore's package quirks and vice versa.
"""
from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text

from app.api.tenancy import _engine, fail
from app.db.session import operator_tx
from app.deps.auth import current_principal, require_operator

router = APIRouter(prefix="/platform/v1/help", tags=["help"])

Scope = Literal["platform", "agentcore", "helix"]


class QuestionIn(BaseModel):
    app: Scope = "platform"
    question: str = Field(min_length=1, max_length=500)
    answer: str = Field(min_length=1)
    sort_order: int = 0

    @field_validator("question", "answer")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        # min_length counts characters, so "   " passes it. The table has a
        # CHECK on btrim() for the same reason; this turns what would be a
        # 500 from the constraint into a 422 that names the field.
        if not v.strip():
            raise ValueError("must not be blank")
        return v.strip()


class QuestionOut(BaseModel):
    id: UUID
    app: str
    question: str
    answer: str
    sort_order: int
    created_at: Any = None
    updated_at: Any = None


@router.get("", response_model=list[QuestionOut])
async def list_questions(request: Request, app: Scope | None = None,
                         principal: dict = Depends(current_principal)) -> Any:
    """Every entry, or those for one product.

    Asking for a product returns its entries AND the platform-wide ones,
    because "how do I add a user" is not less true on the Helix tab.
    """
    async with operator_tx(_engine(request)) as conn:
        rows = (await conn.execute(text("""
            SELECT id, app, question, answer, sort_order, created_at, updated_at
              FROM platform_help_questions
             WHERE CAST(:app AS text) IS NULL
                OR app = CAST(:app AS text)
                OR app = 'platform'
             ORDER BY sort_order, question
        """), {"app": app})).mappings().all()
    return [dict(r) for r in rows]


@router.post("", response_model=QuestionOut,
             status_code=status.HTTP_201_CREATED)
async def create_question(body: QuestionIn, request: Request,
                          operator: dict = Depends(require_operator)) -> Any:
    async with operator_tx(_engine(request)) as conn:
        row = (await conn.execute(text("""
            INSERT INTO platform_help_questions
                   (app, question, answer, sort_order, created_by, updated_by)
            VALUES (:app, :q, :a, :n, CAST(:actor AS uuid), CAST(:actor AS uuid))
            RETURNING id, app, question, answer, sort_order, created_at, updated_at
        """), {"app": body.app, "q": body.question, "a": body.answer,
               "n": body.sort_order,
               "actor": operator.get("person_id")})).mappings().one()
    return dict(row)


@router.put("/{question_id}", response_model=QuestionOut)
async def update_question(question_id: UUID, body: QuestionIn, request: Request,
                          operator: dict = Depends(require_operator)) -> Any:
    async with operator_tx(_engine(request)) as conn:
        row = (await conn.execute(text("""
            UPDATE platform_help_questions
               SET app = :app, question = :q, answer = :a, sort_order = :n,
                   updated_by = CAST(:actor AS uuid), updated_at = now()
             WHERE id = :id
            RETURNING id, app, question, answer, sort_order, created_at, updated_at
        """), {"id": question_id, "app": body.app, "q": body.question,
               "a": body.answer, "n": body.sort_order,
               "actor": operator.get("person_id")})).mappings().first()
    if row is None:
        raise fail(404, "not_found", "question_not_found",
                   "No help entry with that id.")
    return dict(row)


@router.delete("/{question_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_question(question_id: UUID, request: Request,
                          operator: dict = Depends(require_operator)) -> None:
    async with operator_tx(_engine(request)) as conn:
        # RETURNING rather than checking rowcount: a delete that matched
        # nothing and a delete that worked are the same rowcount through some
        # drivers, and answering 204 for an id that never existed hides a typo.
        gone = (await conn.execute(text(
            "DELETE FROM platform_help_questions WHERE id = :id RETURNING id"),
            {"id": question_id})).first()
    if gone is None:
        raise fail(404, "not_found", "question_not_found",
                   "No help entry with that id.")
