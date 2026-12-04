"""POST /v1/ask: one question, cited claims or insufficient evidence."""

from pydantic import BaseModel, Field, field_validator

from fastapi import APIRouter

from app.ask import answer_question

router = APIRouter(tags=["ask"])

_PUBLIC = ("status", "route", "answer", "claims", "gates", "timings_ms", "model", "prompt_version")


class AskBody(BaseModel):
    question: str = Field(min_length=1, max_length=500)

    @field_validator("question")
    @classmethod
    def not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("question is empty")
        return stripped


@router.post("/ask")
def ask(body: AskBody) -> dict:
    result = answer_question(body.question)
    return {key: result[key] for key in _PUBLIC}
