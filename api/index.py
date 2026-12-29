import logging
import os
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

try:
    from app.main import app
except Exception as e:
    import traceback
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    logging.exception("Failed to initialize AuthDesk application")
    app = FastAPI(title="AuthDesk [Startup Error]")
    _show_debug = os.getenv("DEBUG") == "1"
    _detail = f"{type(e).__name__}: {e}\n{traceback.format_exc()}" if _show_debug else "Application failed to initialize. Check server logs."

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD"])
    async def catch_all(full_path: str):
        return JSONResponse(status_code=500, content={"error": "Startup error", "detail": _detail})
