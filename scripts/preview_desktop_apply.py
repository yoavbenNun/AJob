"""Run the synthetic desktop Apply preview on localhost only."""
import gc
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

from src.web.desktop_apply_preview import create_preview_app


if __name__ == "__main__":
    with TemporaryDirectory(prefix="ajob-apply-demo-", ignore_cleanup_errors=True) as scratch:
        try:
            uvicorn.run(create_preview_app(Path(scratch) / "preview"), host="127.0.0.1", port=8766)
        finally:
            # Existing local repositories use SQLite transaction contexts;
            # collect unreachable connections before Windows temp cleanup.
            gc.collect()
