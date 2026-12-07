"""Domande del modello e risposte esplicite dell'utente durante un turno."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

MAX_QUESTIONS = 3
MAX_OPTIONS = 4
MAX_ANSWER = 2000
QuestionText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]
OptionText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=140)]
AnswerText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_ANSWER)]


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: QuestionText
    options: list[OptionText] = Field(default_factory=list, max_length=MAX_OPTIONS)

    @field_validator("options")
    @classmethod
    def distinct_options(cls, options: list[str]) -> list[str]:
        if len({option.casefold() for option in options}) != len(options):
            raise ValueError("Le opzioni devono essere distinte.")
        return options


class Questions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    questions: list[Question] = Field(min_length=1, max_length=MAX_QUESTIONS)


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=80)
    answers: Annotated[list[AnswerText], Field(min_length=1, max_length=MAX_QUESTIONS)] | None


SCHEMA = {
    "type": "object",
    "properties": {"questions": {
        "type": "array", "minItems": 1, "maxItems": MAX_QUESTIONS, "items": Question.model_json_schema(),
    }},
    "required": ["questions"],
    "additionalProperties": False,
}


@dataclass
class Pending:
    id: str
    tool_call_id: str
    questions: list[Question]
    saved_reply: asyncio.Future[dict | None]

    def event(self) -> dict:
        return {"type": "input_requested", "id": self.id, "tool_call_id": self.tool_call_id,
                "questions": [question.model_dump() for question in self.questions]}

    def result(self, answers: list[str] | None) -> dict:
        if answers is None:
            return {"status": "skipped"}
        if len(answers) != len(self.questions):
            raise ValueError("Rispondi a tutte le domande o salta la richiesta.")
        return {"status": "answered", "answers": [{"question": question.question, "answer": answer}
                                                  for question, answer in zip(self.questions, answers, strict=True)]}
