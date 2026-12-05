# dashboard/runner.py
import asyncio
import contextlib
import logging

import uvicorn

from . import config
from .app import create_app


def start_dashboard(bot):
    """Start the web dashboard as a background task. Never raises."""
    if not config.DASHBOARD_ENABLED:
        return None
    try:
        app = create_app(bot)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=config.DASHBOARD_HOST,
                port=config.DASHBOARD_PORT,
                log_level="warning",
                lifespan="off",
                timeout_graceful_shutdown=3,
            )
        )
        # Preserve Discord/asyncio SIGINT & SIGTERM handlers instead of letting Uvicorn overwrite them.
        if hasattr(server, "capture_signals"):
            server.capture_signals = contextlib.nullcontext
        if hasattr(server, "install_signal_handlers"):
            server.install_signal_handlers = lambda: None

        try:
            setattr(bot, "_dashboard_server", server)
        except Exception:
            pass

        async def _serve():
            try:
                await server.serve()
            except asyncio.CancelledError:
                server.should_exit = True
                if getattr(server, "started", False) and hasattr(server, "shutdown"):
                    try:
                        await asyncio.shield(server.shutdown())
                    except Exception:
                        pass
                raise

        coro = _serve()
        try:
            task = asyncio.create_task(coro, name="dashboard")
        except BaseException:
            coro.close()
            raise
        logging.info(
            f"Dashboard starting on http://{config.DASHBOARD_HOST}:{config.DASHBOARD_PORT}"
        )
        return task
    except Exception:
        logging.exception("failed to start dashboard")
        return None
