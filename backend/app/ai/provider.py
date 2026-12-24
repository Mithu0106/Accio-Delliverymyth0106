"""Abstract LLM provider interface with token/cost accounting."""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.agent.intents import ExtractedTurn


@dataclass
class LLMUsage:
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_inr: float = 0.0


def estimate_cost_inr(
    input_tokens: int,
    output_tokens: int,
    input_rate_per_1m: float = 25.0,
    output_rate_per_1m: float = 200.0,
) -> float:
    return (input_tokens * input_rate_per_1m + output_tokens * output_rate_per_1m) / 1_000_000.0


class LLMProvider(ABC):
    """Single-responsibility interface: interpret a masked customer turn into ExtractedTurn."""

    name: str = "base"

    @abstractmethod
    async def extract_intent(
        self,
        *,
        masked_text: str,
        reason_code: str,
        language_hint: str,
        conversation_state: str,
    ) -> tuple[ExtractedTurn, LLMUsage]:
        ...
