"""LoCoMo's final-answer formatting plugin.

Invoked after the standard Agent has finished. It has no graph or search tools.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from mcs.core.request_budget import RequestBudget, request_scope

FORMAT_ONLY_PROMPT = (
    "Convert the supplied answer into the shortest complete answer to the given question. "
    "Preserve the original answer's conclusion, qualifications, and uncertainty. "
    "Do not infer new facts, correct the answer, or use external knowledge. Remove explanation "
    "and citations. If the original answer explicitly says the requested information is absent "
    "or the premise is unsupported, respond exactly: No information available. "
    "Return only the answer, with all requested parts; use comma-separated short items for lists."
)


@dataclass(frozen=True)
class LoCoMoAnswerFormatter:
    """Output plugin receiving only the question and the completed raw answer."""

    model: object
    budget: RequestBudget

    def __call__(self, question: str, reply: str) -> tuple[str, int]:
        with request_scope(self.budget):
            result = self.model.chat(
                [
                    {"role": "system", "content": FORMAT_ONLY_PROMPT},
                    {
                        "role": "user",
                        "content": json.dumps(
                            {"question": question, "answer": reply}, ensure_ascii=False
                        ),
                    },
                ],
                [],
            )
        usage = result.trace.token_usage if result.trace else None
        if usage is None or usage.total_tokens is None or not result.content:
            raise RuntimeError("Missing formatted response or usage")
        return result.content.strip(), usage.total_tokens
