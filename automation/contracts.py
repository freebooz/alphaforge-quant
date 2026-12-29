"""Strict, closed schemas for untrusted model output."""

from pathlib import Path
import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parent
CFG = json.loads((ROOT / "config/policy.json").read_text(encoding="utf8"))
A, B = "AGENT_A", "AGENT_B"
ACCOUNTS = (A, B, "INVESTMENT_AI")


def encode(value):
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )


def sha(value):
    return hashlib.sha256(
        value.encode() if isinstance(value, str) else value
    ).hexdigest()


def policy_hash():
    return sha(
        encode(
            {
                p.relative_to(ROOT).as_posix(): sha(p.read_bytes())
                for d in ["goals", "agents", "config", "schemas"]
                for p in sorted((ROOT / d).iterdir())
                if p.is_file()
            }
        )
    )


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Result(Strict):
    task_id: str
    execution_id: str
    baseline_version: str
    input_digest: str
    limitations: list[str]


class Edit(Strict):
    path: str
    before: str
    after: str


class Development(Result):
    status: Literal["CANDIDATE_READY", "BLOCKED"]
    root_cause: str
    edits: list[Edit] = Field(max_length=6)
    tests: list[str]


class Evaluation(Result):
    status: Literal["ACCEPT", "REJECT", "DEFECT", "INSUFFICIENT"]
    finding: str
    affected_file: str
    reproduction: str
    expected: str
    actual: str
    acceptance: list[str]
    risks: list[str]


def schema(owner):
    return (
        ROOT
        / "schemas"
        / (
            "development-result.schema.json"
            if owner == A
            else "evaluation-result.schema.json"
        )
    )


def validate(task, raw):
    model = Development if task["owner"] == A else Evaluation
    data = model.model_validate_json(raw).model_dump()
    if len(raw.encode()) > CFG["max_output_bytes"] or any(
        data[key] != task[key]
        for key in ("task_id", "execution_id", "input_digest", "baseline_version")
    ):
        raise ValueError("RESULT_IDENTITY")
    return data


if __name__ == "__main__":
    for role, definition in ((A, Development), (B, Evaluation)):
        schema(role).write_text(
            json.dumps(definition.model_json_schema(), indent=2) + "\n", encoding="utf8"
        )
