import os
from dataclasses import dataclass, field
from pathlib import Path

from _paths import bundle_root


@dataclass
class MapConfig:
    """Configuration dataclass for the map tile generator."""

    region_dir: str
    tile_cache_dir: str
    rust_binary: str
    palette_path: str
    biome_colors_path: str
    biome_tints_path: str

    enable_shading: bool = True
    enable_biome_tint: bool = True
    enable_waterflow: bool = True

    render_style: str = "satellite"
    satellite: dict = field(default_factory=dict)

    terrain_depth: bool = True
    terrain_slopes: int = 2
    biome_blending: bool = True
    dimension: str = "overworld"

    redis_url: str = "redis://localhost:6379"
    cache_ttl_seconds: int = 3600
    hover_cache_ttl: int = 300

    tile_size: int = 256
    chunk_blocks: int = 16

    @classmethod
    def from_flat_regions_dir(cls, regions_dir: str) -> "MapConfig":
        """Create MapConfig from flat regions directory path."""
        base = bundle_root()
        data_dir = base / "data"
        rust_name = "mcmap.exe" if os.name == "nt" else "mcmap"
        return cls(
            region_dir=regions_dir,
            tile_cache_dir=str(data_dir / ".map_cache"),
            rust_binary=str(base / "tiler" / "target" / "release" / rust_name),
            palette_path=str(data_dir / "block_colors.json"),
            biome_colors_path=str(data_dir / "biome_colors.json"),
            biome_tints_path=str(data_dir / "biome_tint_blocks.json"),
        )

    @property
    def region_path(self) -> Path:
        """Return Path for region directory."""
        return Path(self.region_dir)

    @property
    def cache_path(self) -> Path:
        """Return Path for tile cache directory."""
        return Path(self.tile_cache_dir)
