"""``python run.py`` — start the server with the configured host and port."""

from __future__ import annotations

import uvicorn

from app import config

if __name__ == "__main__":
    print(f"[openkefu] http://{config.HOST}:{config.PORT}  (data: {config.DATA_DIR})")
    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, log_level="info")
