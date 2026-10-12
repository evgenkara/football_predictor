"""One configuration boundary for operational content assets."""

from pathlib import Path

from django.conf import settings


def content_asset_root(asset_root=None):
    root = Path(asset_root) if asset_root is not None else Path(
        getattr(
            settings,
            "CONTENT_ASSET_ROOT",
            Path(settings.BASE_DIR) / "artifacts" / "content" / "assets",
        )
    )
    return root.resolve()


def safe_asset_path(logical_path, *, asset_root=None):
    root = content_asset_root(asset_root)
    candidate = (root / logical_path).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError("Team crest path escapes the configured content asset root.")
    return candidate
