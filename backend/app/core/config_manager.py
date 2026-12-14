from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from app.schemas.models import StrategyConfigModel

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "strategy_config.yaml"


class ConfigManager:
    def __init__(self, config_path: Path | None = None) -> None:
        env_path = os.getenv("STRATEGY_CONFIG_PATH")
        if config_path is not None:
            self.config_path = Path(config_path)
        elif env_path:
            self.config_path = Path(env_path)
        else:
            self.config_path = DEFAULT_CONFIG_PATH

    def load(self) -> StrategyConfigModel:
        if not self.config_path.exists():
            cfg = StrategyConfigModel()
            self.save(cfg)
            return cfg
        with self.config_path.open("r", encoding="utf-8") as fh:
            raw: dict[str, Any] = yaml.safe_load(fh) or {}
        return StrategyConfigModel.model_validate(raw)

    def save(self, config: StrategyConfigModel) -> StrategyConfigModel:
        validated = StrategyConfigModel.model_validate(config.model_dump())
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        with self.config_path.open("w", encoding="utf-8") as fh:
            yaml.safe_dump(
                validated.model_dump(mode="json"),
                fh,
                allow_unicode=True,
                sort_keys=False,
            )
        return validated
