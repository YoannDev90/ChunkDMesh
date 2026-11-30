import enum
import math
import os
import random
import threading

import json5
from _paths import bundle_root


class ChunkyShape(enum.Enum):
    """https://github.com/pop4959/Chunky/wiki/Shapes"""

    SQUARE = "square"
    CIRCLE = "circle"
    TRIANGLE = "triangle"
    DIAMOND = "diamond"
    PENTAGON = "pentagon"
    HEXAGON = "hexagon"
    STAR = "star"


class ChunkyPattern(enum.Enum):
    """https://github.com/pop4959/Chunky/wiki/Patterns"""

    REGIONS = "regions"
    CONCENTRIC = "concentric"
    LOOP = "loop"
    SPIRAL = "spiral"


SUPPORTED_CHUNK_FORMATS = {"sha256", "raw", "zlib", "zstd"}


class ChunkyDimension(enum.Enum):
    """Minecraft dimension types supported by Chunky."""

    OVERWORLD = "overworld"
    NETHER = "nether"
    END = "end"
    CUSTOM = "custom"


class SupportedLoaders(enum.Enum):
    """Supported Minecraft mod loaders."""

    FABRIC = "fabric"
    FORGE = "forge"
    QUILT = "quilt"
    NEOFORGE = "neoforge"


_config_lock = threading.Lock()


def _default_config_path() -> str:
    """Resolve the world config path for both source and frozen runs.

    A packaged build ships the template under ``data/``; a source checkout keeps
    it in ``server/config/``. Prefer the data copy when present, otherwise fall
    back to the tracked source template so ``run.py server`` works from a clone.
    """
    env_path = os.environ.get("CHUNKMESH_CONFIG_PATH")
    if env_path:
        return env_path

    root = bundle_root()
    data_path = root / "data" / "world_config.json5"
    if data_path.exists():
        return str(data_path)

    source_path = root / "server" / "config" / "world_config.json5"
    if source_path.exists():
        return str(source_path)

    return str(data_path)


class Config:
    """Singleton world configuration loaded from JSON5 file."""

    _instances: dict[str, "Config"] = {}
    _initialized: set[str] = set()

    def __new__(cls, path: str | None = None):
        if path is None:
            path = _default_config_path()
        with _config_lock:
            if path in cls._instances:
                return cls._instances[path]
            instance = super().__new__(cls)
            cls._instances[path] = instance
            return instance

    def __init__(self, path: str | None = None):
        """Initialize Config singleton, load and normalize values from JSON5."""
        if path is None:
            path = _default_config_path()
        with _config_lock:
            if path in self._initialized:
                return
            self._initialized.add(path)
        self._load(path)

    def _load(self, path: str) -> None:
        """Load and normalize the world config from the given JSON5 file."""
        self.path = path
        self.config = load_config(path)
        self._validated = False

        self.minecraft_version: str = self._clean_str(self.config.get("minecraft_version")) or ""
        self.minecraft_loader: str = self._clean_str(self.config.get("minecraft_loader")) or ""
        self.loader_version: str = self._clean_str(self.config.get("loader_version")) or ""
        self.chunky_version: str = self._clean_str(self.config.get("chunky_version")) or ""
        self.world_name: str = self._clean_str(self.config.get("world_name")) or ""
        self.dimension: str = (self._clean_str(self.config.get("dimension")) or "overworld").lower()
        self.map_style: str = (self._clean_str(self.config.get("map_style")) or "satellite").lower()
        if self.map_style not in ("xaero", "satellite"):
            self.map_style = "satellite"
        satellite = self.config.get("map_satellite")
        self.map_satellite: dict = satellite if isinstance(satellite, dict) else {}

        center = self.config.get("center")
        if isinstance(center, (list, tuple)) and len(center) >= 2:
            self.center: list[float | None] = [
                self._coerce_float(center[0], float("nan")),
                self._coerce_float(center[1], float("nan")),
            ]
        else:
            self.center = [float("nan"), float("nan")]

        self.seed: float = self._coerce_float(self.config.get("seed"), float("nan"))
        self.radius: int = self._coerce_int(self.config.get("radius"), 1024)
        self.shape: str = (self._clean_str(self.config.get("shape")) or "square").lower()
        self.pattern: str = (self._clean_str(self.config.get("pattern")) or "regions").lower()
        self.max_clients: int = self._coerce_int(self.config.get("max_clients"), 100)
        self.chunk_format: str = (self._clean_str(self.config.get("chunk_format")) or "sha256").lower()
        if self.chunk_format not in SUPPORTED_CHUNK_FORMATS:
            self.chunk_format = "sha256"
        self.verification: bool = self._coerce_bool(self.config.get("verification"), False)
        self.use_spawn_as_center: bool = False

        self._normalize_defaults()

    def reload(self) -> None:
        """Re-read the config file from disk and re-normalize all values."""
        self._load(self.path)

    def is_unconfigured(self) -> bool:
        """True when the config still holds the NaN template placeholders.

        The bundled world_config.json5 ships with NaN markers for the values
        that must be filled in (version/loader/chunky). A config is considered
        unconfigured until all four are provided.
        """
        return not all([self.minecraft_version, self.minecraft_loader, self.loader_version, self.chunky_version])

    @staticmethod
    def _clean_str(value) -> str | None:
        if value is None:
            return None
        if isinstance(value, float) and math.isnan(value):
            return None
        text = str(value).strip()
        return text or None

    @staticmethod
    def _coerce_int(value, default: int) -> int:
        if isinstance(value, bool):
            return default
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value) if math.isfinite(value) and value.is_integer() else default
        if isinstance(value, str):
            try:
                return int(value.strip())
            except ValueError:
                return default
        return default

    @staticmethod
    def _coerce_float(value, default: float) -> float:
        if isinstance(value, bool):
            return default
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                return default
        return default

    @staticmethod
    def _coerce_bool(value, default: bool = False) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"true", "1", "yes", "on"}:
                return True
            if lowered in {"false", "0", "no", "off"}:
                return False
        if isinstance(value, (int, float)):
            if isinstance(value, float) and math.isnan(value):
                return default
            return bool(value)
        return default

    def save_config(self) -> None:
        """Write current config back to JSON5 file."""
        with open(self.path, "w") as f:
            json5.dump(self.to_dict(), f, indent=4)

    def _normalize_defaults(self) -> None:
        """Normalize config values: center, seed, radius, dimension, shape, pattern."""
        if (
            isinstance(self.center[0], (int, float))
            and isinstance(self.center[1], (int, float))
            and (math.isnan(self.center[0]) or math.isnan(self.center[1]))
        ):
            self.center = [None, None]
            self.use_spawn_as_center = True

        if self.center[0] is None or self.center[1] is None:
            self.center = [None, None]
            self.use_spawn_as_center = True

        if self.radius <= 0:
            raise ValueError("Radius must be a positive integer")

        if math.isnan(self.seed):
            self.seed = random.randint(-(10**18), 10**18)

        valid_dimensions = [d.value for d in ChunkyDimension]
        if self.dimension not in valid_dimensions:
            raise ValueError(f"Invalid dimension: {self.dimension}")

        valid_shapes = [s.value for s in ChunkyShape]
        if self.shape not in valid_shapes:
            raise ValueError(f"Invalid shape: {self.shape}")

        valid_patterns = [p.value for p in ChunkyPattern]
        if self.pattern not in valid_patterns:
            raise ValueError(f"Invalid pattern: {self.pattern}")

        if (
            self.max_clients is None
            or self.max_clients > 100
            or self.max_clients <= 0
            or not isinstance(self.max_clients, int)
        ):
            self.max_clients = 100

    async def validate(self) -> None:
        """Validate config against remote Minecraft/Mojang/Modrinth APIs."""
        if self._validated:
            return

        from mc_modrinth import get_chunky_version
        from mc_utils import get_loader_version
        from mc_versions import get_minecraft_versions

        supported_loaders = [loader.value for loader in SupportedLoaders]
        if self.minecraft_loader not in supported_loaders:
            raise ValueError(f"Invalid Minecraft loader: {self.minecraft_loader}")

        minecraft_versions = await get_minecraft_versions()
        if self.minecraft_version not in minecraft_versions:
            raise ValueError(
                f"Invalid Minecraft version: {self.minecraft_version}. Available: {minecraft_versions[:3]}..."
            )

        loader_versions = await get_loader_version(
            loader=self.minecraft_loader, minecraft_version=self.minecraft_version
        )
        if self.loader_version not in loader_versions:
            raise ValueError(
                f"Invalid loader version: {self.loader_version} for loader "
                f"{self.minecraft_loader} and Minecraft version {self.minecraft_version}"
            )

        chunky_id = await get_chunky_version(
            version=self.chunky_version,
            loader=self.minecraft_loader,
            minecraft_version=self.minecraft_version,
        )
        if not chunky_id:
            raise ValueError(
                f"Invalid Chunky version: {self.chunky_version} for loader "
                f"{self.minecraft_loader} and Minecraft version {self.minecraft_version}"
            )

        self._validated = True

    async def __aenter__(self):
        await self.validate()
        return self

    def to_dict(self) -> dict:
        """Serialize config to dict for API responses."""
        mods_zip_path = bundle_root() / "data" / "mods.zip"
        return {
            "minecraft_version": self.minecraft_version,
            "minecraft_loader": self.minecraft_loader,
            "loader_version": self.loader_version,
            "chunky_version": self.chunky_version,
            "world_name": self.world_name,
            "dimension": self.dimension,
            "map_style": self.map_style,
            "map_satellite": self.map_satellite,
            "center": self.center,
            "seed": self.seed,
            "radius": self.radius,
            "shape": self.shape,
            "pattern": self.pattern,
            "max_clients": self.max_clients,
            "chunk_format": self.chunk_format,
            "verification": self.verification,
            "use_spawn_as_center": self.use_spawn_as_center,
            "has_mods_zip": mods_zip_path.exists(),
        }


def load_config(path: str = "data/world_config.json5") -> dict:
    """Load and parse a JSON5 config file."""
    with open(path) as f:
        return json5.load(f)
