"""Open the isolated mobile Apply preview at http://127.0.0.1:8767/."""
from pathlib import Path
from tempfile import TemporaryDirectory
import gc

import uvicorn

from src.web.desktop_apply_preview import DesktopApplyPreview
from src.web.mobile_apply_preview import create_mobile_preview, preview_loopback


if __name__ == "__main__":
    with TemporaryDirectory(prefix="ajob-mobile-apply-demo-", ignore_cleanup_errors=True) as scratch:
        try:
            preview = DesktopApplyPreview(Path(scratch) / "preview")
            app = preview_loopback(create_mobile_preview(preview), 8767)
            uvicorn.run(app, host="127.0.0.1", port=8767, proxy_headers=False)
        finally:
            gc.collect()
