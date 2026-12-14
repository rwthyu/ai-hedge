from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import pandas as pd

from app.schemas.models import PositionState, TechnicalSnapshot


class BaseStrategyPlugin(ABC):
    """Base class for hot-loaded Python strategy plugins placed in backend/app/strategies/."""

    plugin_id: str = "base_plugin"
    name: str = "Base Strategy Plugin"
    description: str = ""

    @abstractmethod
    def evaluate(
        self,
        symbol: str,
        daily_df: pd.DataFrame,
        technical: TechnicalSnapshot,
        position: PositionState | None = None,
    ) -> dict[str, Any]:
        """Return structured signals/flags without mutating hard risk guardrails."""
