"""Unit tests for the Xaero-compatible palette generator helpers."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from PIL import Image

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "generate_block_palette.py"
_spec = importlib.util.spec_from_file_location("generate_block_palette", _SCRIPT)
assert _spec and _spec.loader
palette = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = palette
_spec.loader.exec_module(palette)


def test_sample_texture_averages_grid_and_skips_transparent_pixels():
    image = Image.new("RGBA", (16, 16), (100, 150, 200, 255))
    image.putpixel((0, 0), (0, 0, 0, 0))
    image.putpixel((2, 0), (0, 0, 0, 5))

    color = palette.sample_texture(image)

    # 8x8 grid, two transparent samples skipped; remaining 62 pixels are uniform.
    assert (color.r, color.g, color.b, color.a) == (100, 150, 200, 255)


def test_sample_texture_uses_first_frame_of_animated_sprite():
    image = Image.new("RGBA", (16, 32), (10, 20, 30, 255))
    for y in range(16, 32):
        for x in range(16):
            image.putpixel((x, y), (250, 0, 0, 255))

    color = palette.sample_texture(image)

    assert (color.r, color.g, color.b) == (10, 20, 30)


def test_sample_colormap_uses_temperature_times_downfall():
    cmap = Image.new("RGB", (256, 256), (0, 0, 0))
    cmap.putpixel((50, 173), (145, 189, 89))

    assert palette._sample_colormap(cmap, 0.8, 0.4) == (145, 189, 89)


def test_sample_colormap_clamps_biome_values():
    cmap = Image.new("RGB", (256, 256), (1, 2, 3))
    cmap.putpixel((255, 255), (9, 9, 9))

    assert palette._sample_colormap(cmap, -2.0, 5.0) == (9, 9, 9)


def test_tint_type_maps_biome_tinted_blocks():
    assert palette.tint_type("minecraft:grass_block", 0) == "grass"
    assert palette.tint_type("minecraft:oak_leaves", 0) == "foliage"
    assert palette.tint_type("minecraft:water", 0) == "water"
    assert palette.tint_type("minecraft:stone", -1) == "none"
    assert palette.tint_type("minecraft:redstone_wire", 0) == "none"


def test_default_models_prefers_snowless_variant():
    blockstate = {
        "variants": {
            "snowy=true": {"model": "minecraft:block/grass_block_snow"},
            "snowy=false": {"model": "minecraft:block/grass_block"},
        }
    }

    assert palette.default_models(blockstate) == ["minecraft:block/grass_block"]


def test_dark_forest_modifier_matches_vanilla_formula():
    assert palette._dark_forest((121, 192, 90)) == (80, 122, 50)
