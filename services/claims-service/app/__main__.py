"""Entry point: python -m app"""
from __future__ import annotations

import uvicorn

from . import config
from .main import app


def main() -> None:
    # log_config=None keeps our JSON root handler for uvicorn's own loggers.
    uvicorn.run(app, host="0.0.0.0", port=config.PORT, log_config=None, access_log=True, proxy_headers=True)


if __name__ == "__main__":
    main()
