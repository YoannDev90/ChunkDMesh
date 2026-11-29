#!/usr/bin/env python3
"""Generate Xaero-compatible block/biome palettes from a Minecraft client jar.

Xaero's World Map derives a map pixel from the block model's largest up-facing
quad (or the particle sprite when the model has no up face), samples the sprite
on an 8x8-ish grid, multiplies it by the biome tint and applies terrain shading.
This script mirrors that palette step so ``mcmap`` can reproduce Xaero's look.

Output (in data/):
  block_colors.json      -- block_name -> {r,g,b,a,tint,short,biome_tint}
  biome_colors.json      -- biome_name -> {grass_color,foliage_color,water_color,...}
  biome_tint_blocks.json -- [block_name, ...] for blocks with a biome tint

Usage:
  python generate_block_palette.py                          # auto-download 1.20.4
  python generate_block_palette.py --version 1.21           # any version
  python generate_block_palette.py --jar path/to/jar        # from existing jar
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
import zipfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    print("Pillow required: pip install pillow", file=sys.stderr)
    sys.exit(1)

VERSION_MANIFEST_URL = "https://launchermeta.mojang.com/mc/game/version_manifest.json"
DEFAULT_WATER_COLOR = 0x3F76E4

# Blocks whose tint index selects a biome color. Xaero delegates this to
# Minecraft's ColorMapColorHandler; the mapping below covers every block that
# can realistically appear as a surface or overlay in a generated world.
WATER_TINT_BLOCKS = {"minecraft:water", "minecraft:flowing_water", "minecraft:bubble_column"}
GRASS_TINT_BLOCKS = {
    "minecraft:grass_block",
    "minecraft:short_grass",
    "minecraft:grass",
    "minecraft:fern",
    "minecraft:tall_grass",
    "minecraft:large_fern",
    "minecraft:potted_fern",
    "minecraft:sugar_cane",
}
FOLIAGE_TINT_BLOCKS = {
    "minecraft:vine",
    "minecraft:lily_pad",
    "minecraft:mangrove_roots",
    "minecraft:moss_carpet",
}
# Blocks that use a non-biome tint (stems, redstone, cauldrons). Their tint is
# computed from block state, so leave them untinted rather than paint them green.
NON_BIOME_TINT_BLOCKS = {
    "minecraft:attached_melon_stem",
    "minecraft:attached_pumpkin_stem",
    "minecraft:melon_stem",
    "minecraft:pumpkin_stem",
    "minecraft:redstone_wire",
    "minecraft:lava_cauldron",
    "minecraft:water_cauldron",
    "minecraft:powder_snow_cauldron",
    "minecraft:stonecutter",
    "minecraft:bamboo_sapling",
}

# Preferred block-state variant keys. The tiler works from block names only, so
# pick the most representative state (e.g. snowy=false, age=0).
PREFERRED_VARIANT_KEYS = (
    "",
    "normal",
    "snowy=false",
    "age=0",
    "stage=0",
    "layers=1",
    "level=0",
    "power=0",
    "distance=7",
    "moisture=0",
    "persistent=false",
    "waterlogged=false",
    "lit=false",
    "powered=false",
    "open=false",
    "half=bottom",
    "part=foot",
    "hinge=left",
    "axis=y",
    "facing=north",
    "north=false",
    "east=false",
    "south=false",
    "west=false",
    "up=false",
    "down=false",
)


# -- helpers -----------------------------------------------------------------


def get_jar_url(version: str) -> str | None:
    try:
        with urllib.request.urlopen(VERSION_MANIFEST_URL, timeout=10) as r:
            manifest = json.loads(r.read())
        for v in manifest.get("versions", []):
            if v["id"] == version:
                with urllib.request.urlopen(v["url"], timeout=10) as r2:
                    return json.loads(r2.read())["downloads"]["client"]["url"]
    except Exception as e:
        print(f"Warning: manifest lookup failed ({e})", file=sys.stderr)
    return None


def download_jar(version: str) -> bytes | None:
    url = get_jar_url(version)
    if not url:
        return None
    print(f"Downloading {version} client jar...", file=sys.stderr)
    try:
        with urllib.request.urlopen(url, timeout=180) as r:
            return r.read()
    except Exception as e:
        print(f"Download failed: {e}", file=sys.stderr)
    return None


@dataclass
class TextureColor:
    r: int
    g: int
    b: int
    a: int


def sample_texture(img: Image.Image) -> TextureColor:
    """Sample a sprite the way Xaero's BlockTextureColorUtils does.

    Xaero takes the smallest sprite dimension (so animated strips only use the
    first frame), samples an evenly spaced grid of at most 8x8 pixels, skips
    nearly transparent pixels and averages the remaining RGBA values.
    """
    img = img.convert("RGBA")
    width, height = img.size
    ts = min(width, height)
    if ts <= 0:
        return TextureColor(0, 0, 0, 0)

    diff = max(1, min(4, ts // 8))
    parts = ts // diff
    red = green = blue = alpha = total = 0
    for i in range(parts):
        for j in range(parts):
            r, g, b, a = img.getpixel((i * diff, j * diff))
            if a > 10:
                red += r
                green += g
                blue += b
                alpha += a
                total += 1

    if total == 0:
        total = 1
    return TextureColor(red // total, green // total, blue // total, alpha // total)


# -- model resolution --------------------------------------------------------


class ModelResolver:
    """Resolve block models through their parent chain and pick the up face."""

    def __init__(self, jar: zipfile.ZipFile):
        self.jar = jar
        self._model_cache: dict[str, dict] = {}

    def _load_json(self, path: str) -> dict:
        try:
            with self.jar.open(path) as f:
                return json.loads(f.read())
        except (KeyError, json.JSONDecodeError, OSError):
            return {}

    @staticmethod
    def _normalize_model(model_id: str) -> str:
        model_id = model_id.removeprefix("minecraft:")
        if not model_id.endswith(".json"):
            model_id += ".json"
        return model_id

    def resolve_model(self, model_id: str, _seen: set[str] | None = None) -> dict:
        model_rel = self._normalize_model(model_id)
        if model_rel in self._model_cache:
            return self._model_cache[model_rel]

        seen = _seen or set()
        if model_rel in seen:
            return {"textures": {}, "elements": []}
        seen.add(model_rel)

        model = self._load_json(f"assets/minecraft/models/{model_rel}")
        parent = self.resolve_model(model["parent"], seen) if model.get("parent") else {"textures": {}, "elements": []}
        resolved = {
            "textures": {**parent.get("textures", {}), **model.get("textures", {})},
            "elements": model.get("elements", parent.get("elements", [])),
        }
        self._model_cache[model_rel] = resolved
        return resolved

    @staticmethod
    def resolve_texture(value: str | None, model: dict) -> str | None:
        textures = model.get("textures", {})
        seen: set[str] = set()
        while isinstance(value, str) and value.startswith("#"):
            key = value[1:]
            if key in seen:
                return None
            seen.add(key)
            value = textures.get(key)
        if not isinstance(value, str):
            return None
        value = value.removeprefix("minecraft:")
        return f"assets/minecraft/textures/{value}.png"

    def _element_up_face(self, element: dict) -> tuple[int, str | None, int] | None:
        face = element.get("faces", {}).get("up")
        if not face:
            return None
        rotation = element.get("rotation", {})
        axis = rotation.get("axis")
        angle = rotation.get("angle", 0)
        if axis in ("x", "z") and angle % 180 != 0:
            return None
        from_ = element.get("from", [0, 0, 0])
        to = element.get("to", [16, 16, 16])
        area = max(0, to[0] - from_[0]) * max(0, to[2] - from_[2])
        return area, face.get("texture"), face.get("tintindex", -1)

    def pick_up_face(self, model: dict) -> tuple[str | None, int, bool]:
        """Return (texture_path, tint_index, is_short) for a resolved model."""
        best: tuple[int, str | None, int] | None = None
        max_y = 0
        for element in model.get("elements", []):
            to = element.get("to", [16, 16, 16])
            max_y = max(max_y, to[1])
            candidate = self._element_up_face(element)
            if candidate and (best is None or candidate[0] > best[0]):
                best = candidate

        is_short = bool(model.get("elements")) and max_y / 16.0 < 0.25
        if best is not None:
            return self.resolve_texture(best[1], model), best[2], is_short

        # No up face (cross models, fluids, etc.): Xaero falls back to the
        # particle sprite and tint index 0.
        textures = model.get("textures", {})
        for key in ("particle", "all", "texture", "side"):
            if key in textures:
                return self.resolve_texture(textures[key], model), 0, is_short
        for value in textures.values():
            resolved = self.resolve_texture(value, model)
            if resolved:
                return resolved, 0, is_short
        return None, 0, is_short


def _variant_score(key: str) -> int:
    score = 0
    for part in key.split(","):
        if part in PREFERRED_VARIANT_KEYS:
            score += 1
    return score


def default_models(blockstate: dict) -> list[str]:
    """Return candidate model ids for a blockstate's representative state."""
    models: list[str] = []
    variants = blockstate.get("variants", {})
    if variants:
        if "" in variants:
            key = ""
        else:
            key = max(variants, key=lambda k: (_variant_score(k), -len(k)))
        variant = variants[key]
        if isinstance(variant, list):
            variant = variant[0] if variant else {}
        if isinstance(variant, dict) and variant.get("model"):
            models.append(variant["model"])

    for part in blockstate.get("multipart", []):
        apply = part.get("apply", {})
        if isinstance(apply, list):
            apply = apply[0] if apply else {}
        if isinstance(apply, dict) and apply.get("model"):
            models.append(apply["model"])
    return models


def tint_type(block_name: str, tint_index: int) -> str:
    if tint_index == -1 or block_name in NON_BIOME_TINT_BLOCKS:
        return "none"
    if block_name in WATER_TINT_BLOCKS:
        return "water"
    if block_name in GRASS_TINT_BLOCKS:
        return "grass"
    if block_name in FOLIAGE_TINT_BLOCKS or block_name.endswith("_leaves"):
        return "foliage"
    return "none"


# -- biome data --------------------------------------------------------------


def _sample_colormap(cmap: Image.Image, temperature: float, downfall: float) -> tuple[int, int, int]:
    """Match Minecraft's GrassColors/FoliageColors lookup.

    The colormap is indexed by (1 - temperature, 1 - temperature * downfall),
    with both biome values clamped to [0, 1] first.
    """
    temperature = max(0.0, min(1.0, temperature))
    downfall = max(0.0, min(1.0, downfall))
    x = max(0, min(255, int((1.0 - temperature) * 255.0)))
    y = max(0, min(255, int((1.0 - temperature * downfall) * 255.0)))
    px = cmap.getpixel((x, y))
    return int(px[0]), int(px[1]), int(px[2])


def _dark_forest(color: tuple[int, int, int]) -> tuple[int, int, int]:
    packed = (color[0] << 16) | (color[1] << 8) | color[2]
    value = ((packed & 0xFEFEFE) + 0x28340A) >> 1
    return (value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF


def extract_biome_colors(jar: zipfile.ZipFile) -> dict[str, dict]:
    """Extract biome grass/foliage/water colors from the jar's data pack."""
    biomes: dict[str, dict] = {}
    colormaps: dict[str, Image.Image] = {}
    for name in ("grass", "foliage"):
        try:
            with jar.open(f"assets/minecraft/textures/colormap/{name}.png") as f:
                colormaps[name] = Image.open(f).convert("RGB")
        except KeyError:
            pass

    prefix = "data/minecraft/worldgen/biome/"
    for path in jar.namelist():
        if not path.startswith(prefix) or not path.endswith(".json"):
            continue
        try:
            with jar.open(path) as f:
                data = json.loads(f.read())
        except (KeyError, json.JSONDecodeError):
            continue

        name = path.removeprefix(prefix).removesuffix(".json")
        if not name.startswith("minecraft:"):
            name = f"minecraft:{name}"
        effects = data.get("effects", {})
        temperature = float(data.get("temperature", 0.5))
        downfall = float(data.get("downfall", 0.5))

        grass = effects.get("grass_color")
        if grass is None and "grass" in colormaps:
            grass_rgb = _sample_colormap(colormaps["grass"], temperature, downfall)
            modifier = effects.get("grass_color_modifier")
            if modifier == "swamp":
                grass_rgb = (0x6A, 0x70, 0x39)
            elif modifier == "dark_forest":
                grass_rgb = _dark_forest(grass_rgb)
        elif grass is not None:
            grass_rgb = ((grass >> 16) & 0xFF, (grass >> 8) & 0xFF, grass & 0xFF)
        else:
            grass_rgb = (140, 190, 100)

        foliage = effects.get("foliage_color")
        if foliage is None and "foliage" in colormaps:
            foliage_rgb = _sample_colormap(colormaps["foliage"], temperature, downfall)
        elif foliage is not None:
            foliage_rgb = ((foliage >> 16) & 0xFF, (foliage >> 8) & 0xFF, foliage & 0xFF)
        else:
            foliage_rgb = (110, 170, 70)

        water = effects.get("water_color", DEFAULT_WATER_COLOR)
        water_rgb = ((water >> 16) & 0xFF, (water >> 8) & 0xFF, water & 0xFF)

        biomes[name] = {
            "grass_color": {"r": grass_rgb[0], "g": grass_rgb[1], "b": grass_rgb[2]},
            "foliage_color": {"r": foliage_rgb[0], "g": foliage_rgb[1], "b": foliage_rgb[2]},
            "water_color": {"r": water_rgb[0], "g": water_rgb[1], "b": water_rgb[2]},
            "temperature": temperature,
            "downfall": downfall,
        }

    return biomes


# -- main pipeline -----------------------------------------------------------


def build_palette_from_jar(jar_data: bytes) -> tuple[dict, dict, list[str]]:
    block_palette: dict[str, dict] = {}
    texture_cache: dict[str, TextureColor | None] = {}

    with zipfile.ZipFile(BytesIO(jar_data)) as jar:
        resolver = ModelResolver(jar)

        def texture_color(path: str | None) -> TextureColor | None:
            if not path:
                return None
            if path not in texture_cache:
                try:
                    with jar.open(path) as f:
                        texture_cache[path] = sample_texture(Image.open(f))
                except Exception:
                    texture_cache[path] = None
            return texture_cache[path]

        blockstate_prefix = "assets/minecraft/blockstates/"
        for name in jar.namelist():
            if not name.startswith(blockstate_prefix) or not name.endswith(".json"):
                continue
            short_name = name.removeprefix(blockstate_prefix).removesuffix(".json")
            block_name = f"minecraft:{short_name}"
            try:
                with jar.open(name) as f:
                    blockstate = json.loads(f.read())
            except (KeyError, json.JSONDecodeError):
                continue

            chosen: tuple[TextureColor, int, bool] | None = None
            for model_id in default_models(blockstate):
                model = resolver.resolve_model(model_id)
                texture, tint_index, is_short = resolver.pick_up_face(model)
                color = texture_color(texture)
                if color is not None:
                    chosen = (color, tint_index, is_short)
                    break

            if chosen is None:
                # Fall back to a direct block/name model, then a texture name.
                model = resolver.resolve_model(f"block/{short_name}")
                texture, tint_index, is_short = resolver.pick_up_face(model)
                color = texture_color(texture)
                if color is None:
                    for prefix in ("assets/minecraft/textures/block/", "assets/minecraft/textures/blocks/"):
                        color = texture_color(f"{prefix}{short_name}.png")
                        if color is not None:
                            tint_index = 0
                            is_short = False
                            break
                if color is not None:
                    chosen = (color, tint_index, is_short)

            if chosen is None:
                continue

            color, tint_index, is_short = chosen
            tint = tint_type(block_name, tint_index)
            block_palette[block_name] = {
                "r": color.r,
                "g": color.g,
                "b": color.b,
                "a": color.a,
                "tint": tint,
                "short": is_short,
                "biome_tint": tint != "none",
            }

        biome_palette = extract_biome_colors(jar)

    tint_blocks = sorted(name for name, entry in block_palette.items() if entry["tint"] != "none")
    print(f"  Block palette: {len(block_palette)} entries", file=sys.stderr)
    print(f"  Biome tint blocks: {len(tint_blocks)}", file=sys.stderr)
    print(f"  Biome palette: {len(biome_palette)} biomes", file=sys.stderr)
    return block_palette, biome_palette, tint_blocks


def build_palette_from_assets(assets_dir: Path) -> tuple[dict, dict, list[str]]:
    """Simplified palette from an extracted assets directory."""
    tex_dir = assets_dir / "textures" / "block"
    if not tex_dir.exists():
        tex_dir = assets_dir / "textures" / "blocks"
    if not tex_dir.exists():
        print(f"Textures not found in {assets_dir}", file=sys.stderr)
        return {}, {}, []

    block_palette: dict[str, dict] = {}
    for tex_file in sorted(tex_dir.glob("*.png")):
        try:
            color = sample_texture(Image.open(tex_file))
        except Exception:
            continue
        name = f"minecraft:{tex_file.stem}"
        tint = tint_type(name, 0 if name in WATER_TINT_BLOCKS | GRASS_TINT_BLOCKS | FOLIAGE_TINT_BLOCKS else -1)
        block_palette[name] = {
            "r": color.r,
            "g": color.g,
            "b": color.b,
            "a": color.a,
            "tint": tint,
            "short": False,
            "biome_tint": tint != "none",
        }
    return block_palette, {}, []


def main():
    parser = argparse.ArgumentParser(description="Generate Xaero-compatible block/biome palette from a Minecraft jar")
    parser.add_argument("--jar", help="Path to Minecraft client jar")
    parser.add_argument("--assets", help="Path to extracted assets directory")
    parser.add_argument("--version", default="1.20.4", help="Minecraft version")
    parser.add_argument("--output-dir", default=None, help="Output directory")
    args = parser.parse_args()

    out_dir = Path(args.output_dir) if args.output_dir else (Path(__file__).resolve().parent.parent / "data")
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.assets:
        print(f"Building from assets: {args.assets}...", file=sys.stderr)
        block_palette, biome_palette, tint_blocks = build_palette_from_assets(Path(args.assets))
    elif args.jar:
        print(f"Building from jar: {args.jar}...", file=sys.stderr)
        with open(args.jar, "rb") as f:
            block_palette, biome_palette, tint_blocks = build_palette_from_jar(f.read())
    else:
        print(f"Downloading Minecraft {args.version}...", file=sys.stderr)
        jar_data = download_jar(args.version)
        if not jar_data:
            print("Download failed.", file=sys.stderr)
            sys.exit(1)
        block_palette, biome_palette, tint_blocks = build_palette_from_jar(jar_data)

    block_path = out_dir / "block_colors.json"
    block_path.write_text(json.dumps(block_palette, indent=2))
    print(f"Wrote {block_path} ({block_path.stat().st_size / 1024:.0f} KB)", file=sys.stderr)

    biome_path = out_dir / "biome_colors.json"
    biome_path.write_text(json.dumps(biome_palette, indent=2))
    print(f"Wrote {biome_path} ({biome_path.stat().st_size / 1024:.0f} KB)", file=sys.stderr)

    tint_path = out_dir / "biome_tint_blocks.json"
    tint_path.write_text(json.dumps(tint_blocks, indent=2))
    print(f"Wrote {tint_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
