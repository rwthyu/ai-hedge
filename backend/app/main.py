from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router
from app.core.agent_council import AgentCouncil
from app.core.alpaca_broker import TradingBroker
from app.core.config_manager import ConfigManager
from app.core.custom_indicators import CustomIndicatorManager
from app.core.data_loader import MarketDataLoader
from app.core.orchestrator import QuantOrchestrator
from app.storage.database import StorageDB

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")


def create_app(
    config_path: Path | None = None,
    db_path: Path | None = None,
    cache_dir: Path | None = None,
    data_mode: str | None = None,
    custom_indicators_dir: Path | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield

    app = FastAPI(
        title="US Swing Quant Studio API",
        version="1.0.0",
        description="美股多周期波段 + 历史相似 K 线 + 4 流派并发 Agent + 动态规则交易系统",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    cfg_mgr = ConfigManager(config_path=config_path)
    db = StorageDB(db_path=db_path)
    loader = MarketDataLoader(cache_dir=cache_dir, mode=data_mode)
    council = AgentCouncil()
    broker = TradingBroker(db=db)
    orch = QuantOrchestrator(
        config_manager=cfg_mgr,
        db=db,
        data_loader=loader,
        council=council,
        broker=broker,
    )

    app.state.config_manager = cfg_mgr
    app.state.db = db
    app.state.data_loader = loader
    app.state.council = council
    app.state.broker = broker
    app.state.orchestrator = orch
    app.state.custom_indicators = CustomIndicatorManager(base_dir=custom_indicators_dir)

    app.include_router(router)
    return app


app = create_app()
