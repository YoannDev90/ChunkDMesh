//! Render a larger synthetic world with many biomes and export one PNG tile
//! per chunk, plus overviews and metadata for the static demo page.
//!
//! Run with `cargo run --release --example world_demo -- <output-dir>`.

use std::collections::{HashMap, HashSet};
use std::path::Path;

use image::imageops::FilterType;
use image::{Rgb, RgbImage};
use minecraft_map_generator::colors::{
    BiomePalette, BiomeTintBlocks, BlockCategories, BlockPalette,
};
use minecraft_map_generator::config::RenderStyle;
use minecraft_map_generator::nbt_parser::{BiomeEntry, BlockEntry, ChunkRawData};
use minecraft_map_generator::renderer::{render_region_chunks, RenderConfig, RenderOutput};
use serde_json::json;

const CHUNKS: i32 = 32;
const TILE: u32 = 256;
const WORLD: i32 = CHUNKS * 16;
const SEA_LEVEL: i32 = 62;
const SEED_GRID: i32 = 5;
const SEED_JITTER: f32 = 34.0;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Surface {
    Grass,
    Sand,
    Snow,
    Stone,
    Gravel,
    Mycelium,
    Cherry,
    Terracotta,
}

#[derive(Clone, Copy)]
struct BiomeDef {
    name: &'static str,
    base: f32,
    amplitude: f32,
    surface: Surface,
    temperature: f32,
    color: [u8; 3],
}

const BIOMES: &[BiomeDef] = &[
    BiomeDef {
        name: "minecraft:plains",
        base: 66.0,
        amplitude: 3.5,
        surface: Surface::Grass,
        temperature: 0.8,
        color: [145, 189, 89],
    },
    BiomeDef {
        name: "minecraft:forest",
        base: 68.0,
        amplitude: 5.0,
        surface: Surface::Grass,
        temperature: 0.7,
        color: [89, 145, 60],
    },
    BiomeDef {
        name: "minecraft:birch_forest",
        base: 69.0,
        amplitude: 5.0,
        surface: Surface::Grass,
        temperature: 0.65,
        color: [128, 167, 85],
    },
    BiomeDef {
        name: "minecraft:dark_forest",
        base: 71.0,
        amplitude: 6.0,
        surface: Surface::Grass,
        temperature: 0.6,
        color: [80, 130, 55],
    },
    BiomeDef {
        name: "minecraft:taiga",
        base: 72.0,
        amplitude: 7.0,
        surface: Surface::Grass,
        temperature: 0.35,
        color: [86, 130, 90],
    },
    BiomeDef {
        name: "minecraft:snowy_taiga",
        base: 74.0,
        amplitude: 8.0,
        surface: Surface::Snow,
        temperature: 0.15,
        color: [128, 160, 145],
    },
    BiomeDef {
        name: "minecraft:snowy_plains",
        base: 68.0,
        amplitude: 4.0,
        surface: Surface::Snow,
        temperature: 0.1,
        color: [160, 190, 170],
    },
    BiomeDef {
        name: "minecraft:desert",
        base: 67.0,
        amplitude: 4.0,
        surface: Surface::Sand,
        temperature: 0.95,
        color: [218, 205, 161],
    },
    BiomeDef {
        name: "minecraft:savanna",
        base: 69.0,
        amplitude: 5.0,
        surface: Surface::Grass,
        temperature: 0.85,
        color: [189, 178, 95],
    },
    BiomeDef {
        name: "minecraft:jungle",
        base: 74.0,
        amplitude: 7.0,
        surface: Surface::Grass,
        temperature: 0.9,
        color: [59, 140, 45],
    },
    BiomeDef {
        name: "minecraft:swamp",
        base: 63.0,
        amplitude: 2.5,
        surface: Surface::Grass,
        temperature: 0.7,
        color: [106, 130, 70],
    },
    BiomeDef {
        name: "minecraft:badlands",
        base: 78.0,
        amplitude: 9.0,
        surface: Surface::Terracotta,
        temperature: 0.9,
        color: [190, 130, 80],
    },
    BiomeDef {
        name: "minecraft:windswept_hills",
        base: 94.0,
        amplitude: 18.0,
        surface: Surface::Stone,
        temperature: 0.3,
        color: [120, 150, 100],
    },
    BiomeDef {
        name: "minecraft:meadow",
        base: 70.0,
        amplitude: 6.0,
        surface: Surface::Grass,
        temperature: 0.5,
        color: [130, 180, 95],
    },
    BiomeDef {
        name: "minecraft:cherry_grove",
        base: 69.0,
        amplitude: 5.0,
        surface: Surface::Cherry,
        temperature: 0.55,
        color: [235, 170, 195],
    },
    BiomeDef {
        name: "minecraft:mushroom_fields",
        base: 67.0,
        amplitude: 4.0,
        surface: Surface::Mycelium,
        temperature: 0.5,
        color: [160, 140, 170],
    },
    BiomeDef {
        name: "minecraft:ocean",
        base: 46.0,
        amplitude: 3.0,
        surface: Surface::Sand,
        temperature: 0.5,
        color: [63, 118, 228],
    },
    BiomeDef {
        name: "minecraft:frozen_ocean",
        base: 49.0,
        amplitude: 3.0,
        surface: Surface::Gravel,
        temperature: 0.1,
        color: [80, 140, 210],
    },
    BiomeDef {
        name: "minecraft:stony_shore",
        base: 64.0,
        amplitude: 4.0,
        surface: Surface::Stone,
        temperature: 0.4,
        color: [120, 130, 120],
    },
    BiomeDef {
        name: "minecraft:sunflower_plains",
        base: 67.0,
        amplitude: 4.0,
        surface: Surface::Grass,
        temperature: 0.8,
        color: [180, 190, 90],
    },
    BiomeDef {
        name: "minecraft:flower_forest",
        base: 69.0,
        amplitude: 5.0,
        surface: Surface::Grass,
        temperature: 0.65,
        color: [110, 160, 75],
    },
];

struct BiomeSeed {
    x: f32,
    z: f32,
    biome: usize,
}

fn lerp(a: f32, b: f32, t: f32) -> f32 {
    a + (b - a) * t
}

fn smoothstep(t: f32) -> f32 {
    t * t * (3.0 - 2.0 * t)
}

fn hash2(x: i32, z: i32, seed: u32) -> f32 {
    let mut h = (x as u32).wrapping_mul(0x9E37_79B1)
        ^ (z as u32).wrapping_mul(0x85EB_CA77)
        ^ seed.wrapping_mul(0xC2B2_AE3D);
    h ^= h >> 15;
    h = h.wrapping_mul(0x2545_F491);
    h ^= h >> 13;
    (h & 0xFFFF) as f32 / 65535.0
}

fn value_noise(x: f32, z: f32, seed: u32) -> f32 {
    let x0 = x.floor() as i32;
    let z0 = z.floor() as i32;
    let tx = smoothstep(x - x0 as f32);
    let tz = smoothstep(z - z0 as f32);
    let a = hash2(x0, z0, seed);
    let b = hash2(x0 + 1, z0, seed);
    let c = hash2(x0, z0 + 1, seed);
    let d = hash2(x0 + 1, z0 + 1, seed);
    lerp(lerp(a, b, tx), lerp(c, d, tx), tz)
}

fn fbm(x: f32, z: f32, seed: u32, octaves: u32) -> f32 {
    let mut total = 0.0;
    let mut amplitude = 0.5;
    let mut frequency = 1.0;
    let mut norm = 0.0;
    for octave in 0..octaves {
        total += amplitude
            * value_noise(
                x * frequency,
                z * frequency,
                seed.wrapping_add(octave * 131),
            );
        norm += amplitude;
        amplitude *= 0.5;
        frequency *= 2.0;
    }
    total / norm
}

fn biome_seeds() -> Vec<BiomeSeed> {
    let cell = WORLD as f32 / SEED_GRID as f32;
    let mut order: Vec<usize> = (0..BIOMES.len()).collect();
    for i in (1..order.len()).rev() {
        let j = (hash2(i as i32, 17, 0xB10E) * (i + 1) as f32) as usize;
        order.swap(i, j);
    }

    let mut seeds = Vec::with_capacity((SEED_GRID * SEED_GRID) as usize);
    let mut index = 0;
    for gx in 0..SEED_GRID {
        for gz in 0..SEED_GRID {
            let jx = (hash2(gx, gz, 11) - 0.5) * 2.0 * SEED_JITTER;
            let jz = (hash2(gx, gz, 12) - 0.5) * 2.0 * SEED_JITTER;
            let biome = if index < order.len() {
                order[index]
            } else {
                (hash2(gx, gz, 13) * BIOMES.len() as f32) as usize
            };
            seeds.push(BiomeSeed {
                x: gx as f32 * cell + cell * 0.5 + jx,
                z: gz as f32 * cell + cell * 0.5 + jz,
                biome,
            });
            index += 1;
        }
    }
    seeds
}

fn sample_biome(x: i32, z: i32, seeds: &[BiomeSeed]) -> (usize, f32, f32) {
    let wx = x as f32 + (fbm(x as f32 / 80.0, z as f32 / 80.0, 71, 3) - 0.5) * 60.0;
    let wz = z as f32 + (fbm(x as f32 / 80.0, z as f32 / 80.0, 72, 3) - 0.5) * 60.0;

    let mut best = [(f32::INFINITY, 0usize); 3];
    for (index, seed) in seeds.iter().enumerate() {
        let dx = wx - seed.x;
        let dz = wz - seed.z;
        let distance = dx * dx + dz * dz;
        if distance < best[0].0 {
            best[2] = best[1];
            best[1] = best[0];
            best[0] = (distance, index);
        } else if distance < best[1].0 {
            best[2] = best[1];
            best[1] = (distance, index);
        } else if distance < best[2].0 {
            best[2] = (distance, index);
        }
    }

    let mut base = 0.0;
    let mut amplitude = 0.0;
    let mut weight_sum = 0.0;
    for (distance, index) in best {
        let weight = 1.0 / (distance.sqrt() + 1.0);
        let biome = &BIOMES[seeds[index].biome];
        base += biome.base * weight;
        amplitude += biome.amplitude * weight;
        weight_sum += weight;
    }

    (
        seeds[best[0].1].biome,
        base / weight_sum,
        amplitude / weight_sum,
    )
}

fn terrain_at(x: i32, z: i32, seeds: &[BiomeSeed]) -> (i32, usize, bool) {
    let (biome_index, base, amplitude) = sample_biome(x, z, seeds);
    let broad = fbm(x as f32 / 110.0, z as f32 / 110.0, 101, 4);
    let detail = fbm(x as f32 / 28.0, z as f32 / 28.0, 202, 3);
    let mut height = base + (broad - 0.5) * 2.0 * amplitude + (detail - 0.5) * 3.0;

    if BIOMES[biome_index].base > 85.0 {
        let ridge = 1.0 - (fbm(x as f32 / 70.0, z as f32 / 70.0, 303, 3) - 0.5).abs() * 2.0;
        height += ridge * 8.0;
    }

    let river_z = 256.0 + 70.0 * (x as f32 / 60.0).sin() + 18.0 * (x as f32 / 23.0).sin();
    let is_river = (z as f32 - river_z).abs() < 4.0;
    if is_river {
        height = height.min(58.0);
    }

    (
        height.round().clamp(-20.0, 120.0) as i32,
        biome_index,
        is_river,
    )
}

fn surface_block(surface: Surface, height: i32, x: i32, z: i32) -> &'static str {
    match surface {
        Surface::Grass => "minecraft:grass_block",
        Surface::Sand => "minecraft:sand",
        Surface::Snow => "minecraft:snow_block",
        Surface::Stone => {
            if hash2(x, z, 555) < 0.25 {
                "minecraft:gravel"
            } else {
                "minecraft:stone"
            }
        }
        Surface::Gravel => "minecraft:gravel",
        Surface::Mycelium => "minecraft:mycelium",
        Surface::Cherry => "minecraft:cherry_leaves",
        Surface::Terracotta => match ((height / 4) + (x / 7)).rem_euclid(4) {
            0 => "minecraft:terracotta",
            1 => "minecraft:orange_terracotta",
            2 => "minecraft:yellow_terracotta",
            _ => "minecraft:red_sand",
        },
    }
}

fn biome_for_column(height: i32, biome_index: usize, is_river: bool) -> (&'static str, Surface) {
    if is_river {
        return ("minecraft:river", Surface::Sand);
    }

    let biome = &BIOMES[biome_index];
    if height < SEA_LEVEL - 1 {
        if biome.temperature < 0.25 {
            ("minecraft:frozen_ocean", Surface::Gravel)
        } else {
            ("minecraft:ocean", Surface::Sand)
        }
    } else if height <= SEA_LEVEL + 2 {
        if biome.temperature < 0.25 {
            ("minecraft:snowy_beach", Surface::Sand)
        } else {
            ("minecraft:beach", Surface::Sand)
        }
    } else if height > 98 {
        if biome.temperature < 0.35 {
            ("minecraft:snowy_plains", Surface::Snow)
        } else {
            ("minecraft:windswept_hills", Surface::Stone)
        }
    } else if biome.name == "minecraft:ocean" || biome.name == "minecraft:frozen_ocean" {
        ("minecraft:stony_shore", Surface::Stone)
    } else {
        (biome.name, biome.surface)
    }
}

fn make_chunk(
    cx: i32,
    cz: i32,
    seeds: &[BiomeSeed],
) -> (ChunkRawData, String, HashMap<String, usize>) {
    let mut blocks = Vec::new();
    let mut biomes = Vec::new();
    let mut counts: HashMap<String, usize> = HashMap::new();

    for lx in 0..16i32 {
        for lz in 0..16i32 {
            let x = cx * 16 + lx;
            let z = cz * 16 + lz;
            let (height, biome_index, is_river) = terrain_at(x, z, seeds);
            let (biome_name, surface) = biome_for_column(height, biome_index, is_river);

            blocks.push(BlockEntry {
                local_x: lx as u8,
                local_z: lz as u8,
                y: height as i16,
                block_name: surface_block(surface, height, x, z).to_string(),
            });

            if height < SEA_LEVEL {
                for y in (height + 1)..=SEA_LEVEL {
                    blocks.push(BlockEntry {
                        local_x: lx as u8,
                        local_z: lz as u8,
                        y: y as i16,
                        block_name: "minecraft:water".to_string(),
                    });
                }
            }

            biomes.push(BiomeEntry {
                local_x: lx as u8,
                y: if height < SEA_LEVEL {
                    SEA_LEVEL
                } else {
                    height
                }
                .clamp(-64, 320) as i16,
                local_z: lz as u8,
                biome_name: biome_name.to_string(),
            });
            *counts.entry(biome_name.to_string()).or_insert(0) += 1;
        }
    }

    let dominant = counts
        .iter()
        .max_by_key(|(_, count)| *count)
        .map(|(name, _)| name.clone())
        .unwrap_or_else(|| "minecraft:plains".to_string());

    (
        ChunkRawData {
            chunk_x: cx,
            chunk_z: cz,
            blocks,
            biomes,
            data_version: 0,
            incomplete: false,
        },
        dominant,
        counts,
    )
}

fn block_palette() -> BlockPalette {
    BlockPalette::from_json(
        r#"{
            "minecraft:grass_block": {"r":120,"g":160,"b":80,"a":255,"tint":"grass","short":false},
            "minecraft:sand": {"r":218,"g":205,"b":161,"a":255,"tint":"none","short":false},
            "minecraft:snow_block": {"r":240,"g":250,"b":250,"a":255,"tint":"none","short":false},
            "minecraft:stone": {"r":125,"g":125,"b":125,"a":255,"tint":"none","short":false},
            "minecraft:gravel": {"r":136,"g":126,"b":126,"a":255,"tint":"none","short":false},
            "minecraft:mycelium": {"r":130,"g":110,"b":130,"a":255,"tint":"none","short":false},
            "minecraft:cherry_leaves": {"r":235,"g":160,"b":190,"a":255,"tint":"none","short":false},
            "minecraft:terracotta": {"r":150,"g":90,"b":60,"a":255,"tint":"none","short":false},
            "minecraft:orange_terracotta": {"r":180,"g":110,"b":60,"a":255,"tint":"none","short":false},
            "minecraft:yellow_terracotta": {"r":200,"g":170,"b":90,"a":255,"tint":"none","short":false},
            "minecraft:red_sand": {"r":190,"g":110,"b":60,"a":255,"tint":"none","short":false},
            "minecraft:water": {"r":179,"g":179,"b":179,"a":180,"tint":"water","short":false}
        }"#,
    )
}

fn biome_palette() -> BiomePalette {
    BiomePalette::from_json(
        r#"{
            "minecraft:plains": {"grass_color":{"r":145,"g":189,"b":89},"foliage_color":{"r":119,"g":171,"b":47},"water_color":{"r":63,"g":118,"b":228},"temperature":0.8,"downfall":0.4},
            "minecraft:forest": {"grass_color":{"r":89,"g":145,"b":60},"foliage_color":{"r":59,"g":123,"b":43},"water_color":{"r":63,"g":118,"b":228},"temperature":0.7,"downfall":0.8},
            "minecraft:birch_forest": {"grass_color":{"r":128,"g":167,"b":85},"foliage_color":{"r":110,"g":156,"b":66},"water_color":{"r":63,"g":118,"b":228},"temperature":0.6,"downfall":0.6},
            "minecraft:dark_forest": {"grass_color":{"r":80,"g":130,"b":55},"foliage_color":{"r":60,"g":110,"b":45},"water_color":{"r":63,"g":118,"b":228},"temperature":0.6,"downfall":0.8},
            "minecraft:taiga": {"grass_color":{"r":86,"g":130,"b":90},"foliage_color":{"r":68,"g":110,"b":72},"water_color":{"r":63,"g":118,"b":228},"temperature":0.3,"downfall":0.8},
            "minecraft:snowy_taiga": {"grass_color":{"r":128,"g":160,"b":145},"foliage_color":{"r":110,"g":145,"b":130},"water_color":{"r":80,"g":140,"b":210},"temperature":0.1,"downfall":0.5},
            "minecraft:snowy_plains": {"grass_color":{"r":160,"g":190,"b":170},"foliage_color":{"r":140,"g":175,"b":155},"water_color":{"r":80,"g":140,"b":210},"temperature":0.1,"downfall":0.4},
            "minecraft:desert": {"grass_color":{"r":191,"g":183,"b":85},"foliage_color":{"r":174,"g":160,"b":80},"water_color":{"r":63,"g":118,"b":228},"temperature":0.9,"downfall":0.1},
            "minecraft:savanna": {"grass_color":{"r":189,"g":178,"b":95},"foliage_color":{"r":174,"g":160,"b":80},"water_color":{"r":63,"g":118,"b":228},"temperature":0.8,"downfall":0.2},
            "minecraft:jungle": {"grass_color":{"r":59,"g":140,"b":45},"foliage_color":{"r":45,"g":120,"b":35},"water_color":{"r":63,"g":118,"b":228},"temperature":0.9,"downfall":0.9},
            "minecraft:swamp": {"grass_color":{"r":106,"g":130,"b":70},"foliage_color":{"r":90,"g":115,"b":60},"water_color":{"r":60,"g":90,"b":70},"temperature":0.7,"downfall":0.8},
            "minecraft:badlands": {"grass_color":{"r":190,"g":130,"b":80},"foliage_color":{"r":170,"g":110,"b":70},"water_color":{"r":63,"g":118,"b":228},"temperature":0.9,"downfall":0.1},
            "minecraft:windswept_hills": {"grass_color":{"r":120,"g":150,"b":100},"foliage_color":{"r":100,"g":135,"b":85},"water_color":{"r":63,"g":118,"b":228},"temperature":0.3,"downfall":0.4},
            "minecraft:meadow": {"grass_color":{"r":130,"g":180,"b":95},"foliage_color":{"r":110,"g":160,"b":75},"water_color":{"r":63,"g":118,"b":228},"temperature":0.5,"downfall":0.5},
            "minecraft:cherry_grove": {"grass_color":{"r":140,"g":185,"b":110},"foliage_color":{"r":220,"g":160,"b":190},"water_color":{"r":63,"g":118,"b":228},"temperature":0.6,"downfall":0.6},
            "minecraft:mushroom_fields": {"grass_color":{"r":160,"g":140,"b":170},"foliage_color":{"r":140,"g":120,"b":150},"water_color":{"r":63,"g":118,"b":228},"temperature":0.5,"downfall":0.5},
            "minecraft:ocean": {"grass_color":{"r":124,"g":189,"b":107},"foliage_color":{"r":91,"g":171,"b":70},"water_color":{"r":50,"g":100,"b":200},"temperature":0.5,"downfall":0.5},
            "minecraft:frozen_ocean": {"grass_color":{"r":150,"g":180,"b":170},"foliage_color":{"r":130,"g":165,"b":155},"water_color":{"r":80,"g":140,"b":210},"temperature":0.1,"downfall":0.5},
            "minecraft:stony_shore": {"grass_color":{"r":120,"g":130,"b":120},"foliage_color":{"r":100,"g":110,"b":100},"water_color":{"r":63,"g":118,"b":228},"temperature":0.4,"downfall":0.4},
            "minecraft:sunflower_plains": {"grass_color":{"r":180,"g":190,"b":90},"foliage_color":{"r":160,"g":175,"b":70},"water_color":{"r":63,"g":118,"b":228},"temperature":0.8,"downfall":0.4},
            "minecraft:flower_forest": {"grass_color":{"r":110,"g":160,"b":75},"foliage_color":{"r":90,"g":140,"b":60},"water_color":{"r":63,"g":118,"b":228},"temperature":0.6,"downfall":0.7},
            "minecraft:beach": {"grass_color":{"r":145,"g":189,"b":89},"foliage_color":{"r":119,"g":171,"b":47},"water_color":{"r":63,"g":118,"b":228},"temperature":0.8,"downfall":0.4},
            "minecraft:snowy_beach": {"grass_color":{"r":160,"g":190,"b":170},"foliage_color":{"r":140,"g":175,"b":155},"water_color":{"r":80,"g":140,"b":210},"temperature":0.1,"downfall":0.4},
            "minecraft:river": {"grass_color":{"r":145,"g":189,"b":89},"foliage_color":{"r":119,"g":171,"b":47},"water_color":{"r":55,"g":110,"b":220},"temperature":0.7,"downfall":0.5}
        }"#,
    )
}

fn categories() -> BlockCategories {
    BlockCategories {
        water: HashSet::from(["minecraft:water".to_string(), "minecraft:lava".to_string()]),
        air: HashSet::from(["minecraft:air".to_string()]),
        plant: HashSet::new(),
    }
}

fn write_overview(outputs: &[(i32, i32, RenderOutput)], out: &Path, name: &str, size: u32) {
    let tile_size = size / CHUNKS as u32;
    let mut canvas = RgbImage::from_pixel(size, size, Rgb([10, 10, 10]));
    for (cx, cz, output) in outputs {
        let tile = image::load_from_memory(&output.png_data)
            .expect("valid tile")
            .to_rgb8();
        let small = image::imageops::resize(&tile, tile_size, tile_size, FilterType::Lanczos3);
        image::imageops::replace(
            &mut canvas,
            &small,
            (*cx as u32 * tile_size) as i64,
            (*cz as u32 * tile_size) as i64,
        );
    }
    canvas.save(out.join(name)).expect("save overview");
}

fn main() {
    let out_dir = std::env::args()
        .nth(1)
        .unwrap_or_else(|| "demo_output/world".to_string());
    std::fs::create_dir_all(&out_dir).expect("create output dir");
    let out = Path::new(&out_dir);
    let tiles_dir = out.join("tiles");
    std::fs::create_dir_all(&tiles_dir).expect("create tiles dir");

    let seeds = biome_seeds();
    let mut chunks = Vec::with_capacity((CHUNKS * CHUNKS) as usize);
    let mut tile_meta = Vec::with_capacity((CHUNKS * CHUNKS) as usize);
    let mut biome_counts: HashMap<String, usize> = HashMap::new();

    for cx in 0..CHUNKS {
        for cz in 0..CHUNKS {
            let (chunk, dominant, counts) = make_chunk(cx, cz, &seeds);
            for (name, count) in counts {
                *biome_counts.entry(name).or_insert(0) += count;
            }
            chunks.push(chunk);
            tile_meta.push(json!({"x": cx, "z": cz, "biome": dominant}));
        }
    }

    let palette = block_palette();
    let biome_palette = biome_palette();
    let categories = categories();

    let mut satellite = RenderConfig {
        style: RenderStyle::Satellite,
        ..RenderConfig::default()
    };
    satellite.satellite.hillshade_strength = 0.65;
    satellite.satellite.ambient_occlusion = 0.35;
    satellite.satellite.block_outline = 0.0;
    satellite.satellite.height_smoothing = 0;
    satellite.satellite.micro_detail = 0.01;

    let start = std::time::Instant::now();
    let outputs = render_region_chunks(
        &chunks,
        &satellite,
        &palette,
        &biome_palette,
        &BiomeTintBlocks::empty(),
        &categories,
    );
    eprintln!("Satellite render: {:?}", start.elapsed());

    for (cx, cz, output) in &outputs {
        std::fs::write(
            tiles_dir.join(format!("z5_x{cx}_z{cz}.png")),
            &output.png_data,
        )
        .expect("write tile");
    }

    // The full-world overview is downscaled a lot; smoothing the relief there
    // avoids the moiré that raw per-block shading creates at low zoom. The
    // individual tiles above keep the raw block look.
    let mut overview_config = satellite.clone();
    overview_config.satellite.height_smoothing = 3;
    overview_config.satellite.ambient_occlusion = 0.18;
    overview_config.satellite.hillshade_strength = 0.55;
    overview_config.satellite.micro_detail = 0.004;
    let start = std::time::Instant::now();
    let overview_outputs = render_region_chunks(
        &chunks,
        &overview_config,
        &palette,
        &biome_palette,
        &BiomeTintBlocks::empty(),
        &categories,
    );
    eprintln!("Overview render: {:?}", start.elapsed());
    write_overview(&overview_outputs, out, "world_overview.png", 2048);
    write_overview(&overview_outputs, out, "world_overview_4k.png", 4096);

    let start = std::time::Instant::now();
    let xaero = render_region_chunks(
        &chunks,
        &RenderConfig::default(),
        &palette,
        &biome_palette,
        &BiomeTintBlocks::empty(),
        &categories,
    );
    eprintln!("Xaero render: {:?}", start.elapsed());
    write_overview(&xaero, out, "world_overview_xaero.png", 2048);

    let mut biome_stats: Vec<_> = BIOMES
        .iter()
        .map(|biome| {
            json!({
                "name": biome.name,
                "color": biome.color,
                "count": biome_counts.get(biome.name).copied().unwrap_or(0),
            })
        })
        .collect();
    biome_stats.sort_by(|a, b| b["count"].as_u64().cmp(&a["count"].as_u64()));

    let meta = json!({
        "world_blocks": WORLD,
        "chunks": CHUNKS,
        "tile_size": TILE,
        "sea_level": SEA_LEVEL,
        "style": "satellite",
        "biomes": biome_stats,
        "tiles": tile_meta,
    });
    std::fs::write(
        out.join("world_meta.json"),
        serde_json::to_string(&meta).expect("serialize metadata"),
    )
    .expect("write metadata");
    std::fs::write(out.join("index.html"), include_str!("world_demo.html")).expect("write page");

    println!(
        "Wrote {} chunks, {} tiles, overviews and world_meta.json to {}",
        chunks.len(),
        outputs.len(),
        out.display()
    );
}
