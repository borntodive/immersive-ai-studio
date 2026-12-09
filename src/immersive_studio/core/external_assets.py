"""External reference assets (textures, maps, ...) with mandatory licence and provenance.

Plugins declare the assets they would like to use (``TemplateResult.external_assets``);
the pipeline fetches them through :class:`AssetFetcher`, which enforces:

* a declared licence and credit for every asset (no licence -> not used);
* https (or local ``file://``) URLs only, bounded size, optional sha256 pinning;
* a content-addressed local cache, so re-runs are offline and reproducible.

If an asset cannot be fetched the pipeline falls back to the procedural look and
reports it in the quality report; it never renders with an unlicensed file.
"""
from __future__ import annotations

import hashlib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_BYTES = 64 * 1024 * 1024
UA = "immersive-ai-studio/0.1 (+https://github.com/borntodive/immersive-ai-studio)"
Fetch = Callable[[str], bytes]


class AssetUnavailable(RuntimeError):
    pass


class ExternalAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]*$")
    url: str
    kind: Literal["image"] = "image"
    license: str = Field(min_length=2)  # e.g. "Public domain (NASA)", "CC BY 4.0"
    credit: str = Field(min_length=2)  # attribution line for end credits
    source_url: str = ""  # human-readable page describing the asset
    sha256: str = ""  # optional pin; when set the download must match
    # verified copy shipped with the plugin (licence permitting); preferred over the network, so
    # renders are reproducible even if the upstream file changes or disappears
    mirror_path: str = ""
    # downscale wider images to this width on download (0 = keep as served); the sha256 pin then
    # refers to the downscaled file. Keeps huge mission mosaics usable as textures.
    max_width: int = Field(default=0, ge=0)
    notes: str = ""

    @field_validator("url")
    @classmethod
    def _scheme(cls, v: str) -> str:
        if urllib.parse.urlparse(v).scheme not in ("https", "file"):
            raise ValueError("external assets must use https:// (or file:// for local copies)")
        return v

    @field_validator("license")
    @classmethod
    def _known(cls, v: str) -> str:
        if v.strip().lower() in ("unknown", "n/a", "none", "?"):
            raise ValueError("an explicit licence is required")
        return v

    def credit_line(self) -> str:
        return f"{self.credit} ({self.license})"


def _urllib_fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"user-agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read(MAX_BYTES + 1)
    except (urllib.error.URLError, OSError) as exc:
        raise AssetUnavailable(f"{url}: {exc}") from None
    return data


def prepare(asset: ExternalAsset, data: bytes) -> bytes:
    """Apply the asset's declared post-processing (downscale) to downloaded bytes."""
    if not asset.max_width:
        return data
    import io

    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None  # trusted, size-bounded download of a declared asset
    im = Image.open(io.BytesIO(data))
    if im.width <= asset.max_width:
        return data
    h = max(1, round(im.height * asset.max_width / im.width))
    im = im.resize((asset.max_width, h), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    if (im.format or Path(urllib.parse.urlparse(asset.url).path).suffix.lower()) in ("PNG", ".png"):
        im.save(out, format="PNG", optimize=True)
    else:
        im.convert("RGB").save(out, format="JPEG", quality=92, subsampling=0)
    return out.getvalue()


class AssetFetcher:
    def __init__(self, cache_dir: Path, fetch: Fetch | None = None, allow_network: bool = True):
        self.cache = Path(cache_dir)
        self.fetch = fetch or _urllib_fetch
        self.allow_network = allow_network

    def _cached(self, asset: ExternalAsset) -> Path:
        key = hashlib.sha256(asset.url.encode()).hexdigest()[:16]
        ext = Path(urllib.parse.urlparse(asset.url).path).suffix.lower() or ".bin"
        return self.cache / f"{asset.id}-{key}{ext}"

    def get(self, asset: ExternalAsset) -> tuple[Path, str]:
        """Return (local path, sha256). Raises AssetUnavailable."""
        path = self._cached(asset)
        mirror = Path(asset.mirror_path) if asset.mirror_path else None
        if not path.exists() and mirror is not None and mirror.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(mirror.read_bytes())
        if not path.exists():
            if not self.allow_network and not asset.url.startswith("file:"):
                raise AssetUnavailable(f"{asset.id}: network fetch disabled and not cached")
            data = self.fetch(asset.url)
            if len(data) > MAX_BYTES:
                raise AssetUnavailable(f"{asset.id}: larger than {MAX_BYTES} bytes")
            if not data:
                raise AssetUnavailable(f"{asset.id}: empty download")
            data = prepare(asset, data)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".part")
            tmp.write_bytes(data)
            tmp.replace(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if asset.sha256 and digest != asset.sha256:
            path.unlink(missing_ok=True)
            raise AssetUnavailable(f"{asset.id}: sha256 mismatch (got {digest})")
        return path, digest


def mirror(asset: ExternalAsset, fetch: Fetch | None = None) -> tuple[Path, str]:
    """Download ``asset.url`` into ``asset.mirror_path`` (maintainer tool; run where the network is allowed)."""
    if not asset.mirror_path:
        raise ValueError(f"{asset.id} has no mirror_path")
    data = (fetch or _urllib_fetch)(asset.url)
    if not data or len(data) > MAX_BYTES:
        raise AssetUnavailable(f"{asset.id}: bad download ({len(data)} bytes)")
    data = prepare(asset, data)
    dst = Path(asset.mirror_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    return dst, hashlib.sha256(data).hexdigest()
