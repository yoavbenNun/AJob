"""Run only the synthetic Concept B desktop workspace on loopback."""
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
import uvicorn

from src.web.desktop_apply_preview import create_preview_app

if __name__ == "__main__":
    with TemporaryDirectory(prefix="ajob-focused-demo-", ignore_cleanup_errors=True) as scratch:
        try:
            uvicorn.run(create_preview_app(Path(scratch) / "preview", focused_workspace=True),
                        host="127.0.0.1", port=8767)
        finally:
            gc.collect()
