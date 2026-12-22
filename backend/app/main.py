from __future__ import annotations

import asyncio
import contextlib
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
    cfg_mgr = ConfigManager(config_path=config_path)
    db = StorageDB(db_path=db_path)
    loader = MarketDataLoader(cache_dir=cache_dir, mode=data_mode)
    council = AgentCouncil(db=db)
    broker = TradingBroker(db=db, use_alpaca=False if data_mode == "synthetic" else None)
    orch = QuantOrchestrator(
        config_manager=cfg_mgr,
        db=db,
        data_loader=loader,
        council=council,
        broker=broker,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        monitor_task: asyncio.Task | None = None
        monitor_disabled = os.getenv("DISABLE_ALPACA_MONITOR", "").lower() == "true"
        if broker.use_alpaca and data_mode != "synthetic" and not monitor_disabled:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(broker.reconcile_with_alpaca)

            async def _monitor_loop() -> None:
                interval = max(15, int(os.getenv("ALPACA_MONITOR_INTERVAL_SEC", "60")))
                tick = 0
                while True:
                    await asyncio.sleep(interval)
                    tick += 1
                    try:
                        clock = await asyncio.to_thread(broker.get_market_clock)
                        is_open = bool(clock and clock.get("is_open"))
                        if is_open or tick % 5 == 0:
                            await asyncio.to_thread(orch.run_position_lifecycle_check)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        pass

            monitor_task = asyncio.create_task(_monitor_loop())
        try:
            yield
        finally:
            if monitor_task is not None:
                monitor_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await monitor_task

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
