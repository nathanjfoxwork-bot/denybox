"""python -m denybox"""
from __future__ import annotations

import os

import uvicorn
from dotenv import load_dotenv

from pathlib import Path

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

if __name__ == "__main__":
    host = os.environ.get("DENYBOX_HOST", "127.0.0.1")
    port = int(os.environ.get("DENYBOX_PORT", "8787"))
    uvicorn.run("denybox.app:app", host=host, port=port, reload=False)
