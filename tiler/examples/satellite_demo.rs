//! Render a synthetic 128×128 block island in both styles.
//!
//! Run with `cargo run --release --example satellite_demo -- <output-dir>`.

use std::collections::HashSet;
use std::path::Path;

use image::{Rgb, RgbImage};
use minecraft_map_generator::colors::{
    BiomePalette, BiomeTintBlocks, BlockCategories, BlockPalette,
};
use minecraft_map_generator::config::RenderStyle;
use minecraft_map_generator::nbt_parser::{BiomeEntry, BlockEntry, ChunkRawData};
use minecraft_map_generator::renderer::{render_region_chunks, RenderConfig};

const CHUNKS: i32 = 8;
const TILE: u32 = 256;
const SEA_LEVEL: i32 = 62;

fn height_at(x: i32, z: i32) -> i32 {
    let fx = x as f32 * 0.045;
    let fz = z as f32 * 0.045;
    let mut height = 63.0
        + 9.0 * (fx * 1.3).sin() * (fz * 1.1).cos()
        + 5.0 * (fx * 2.3 + fz * 0.7).sin()
        + 3.0 * (fz * 3.1 - fx * 0.4).cos();
    // A ridge on the east side gives the hillshade a strong feature.
    height += (-((x as f32 - 88.0).powi(2) / 420.0)).exp() * 20.0;
    height.round() as i32
}

fn chunk(cx: i32, cz: i32) -> ChunkRawData {
    let mut blocks = Vec::new();
    let mut biomes = Vec::new();
    for lx in 0..16i32 {
        for lz in 0..16i32 {
            let x = cx * 16 + lx;
            let z = cz * 16 + lz;
            let height = height_at(x, z);
            let biome = if height < SEA_LEVEL - 3 {
                "minecraft:ocean"
            } else if x < 64 {
                "minecraft:forest"
            } else {
                "minecraft:plains"
            };
            let surface = if height < SEA_LEVEL {
                "minecraft:sand"
            } else if height <= SEA_LEVEL + 2 {
                "minecraft:sand"
            } else if height > 80 {
                "minecraft:snow_block"
            } else {
                "minecraft:grass_block"
            };

            blocks.push(BlockEntry {
                local_x: lx as u8,
                local_z: lz as u8,
                y: height as i16,
                block_name: surface.to_string(),
            });
            if height < SEA_LEVEL {
                for y in height + 1..=SEA_LEVEL {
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
                y: height.clamp(-64, 320) as i16,
                local_z: lz as u8,
                biome_name: biome.to_string(),
            });
        }
    }
    ChunkRawData {
        chunk_x: cx,
        chunk_z: cz,
        blocks,
        biomes,
        data_version: 0,
        incomplete: false,
    }
}

fn palette() -> BlockPalette {
    BlockPalette::from_json(
        r#"{
            "minecraft:grass_block": {"r":120,"g":160,"b":80,"a":255,"tint":"grass","short":false},
            "minecraft:sand": {"r":218,"g":205,"b":161,"a":255,"tint":"none","short":false},
            "minecraft:stone": {"r":125,"g":125,"b":125,"a":255,"tint":"none","short":false},
            "minecraft:snow_block": {"r":240,"g":250,"b":250,"a":255,"tint":"none","short":false},
            "minecraft:water": {"r":179,"g":179,"b":179,"a":180,"tint":"water","short":false},
            "minecraft:lava": {"r":207,"g":82,"b":19,"a":255,"tint":"none","short":false}
        }"#,
    )
}

fn biome_palette() -> BiomePalette {
    BiomePalette::from_json(
        r#"{
            "minecraft:plains": {
                "grass_color":{"r":145,"g":189,"b":89},
                "foliage_color":{"r":119,"g":171,"b":47},
                "water_color":{"r":63,"g":118,"b":228},
                "temperature":0.8,"downfall":0.4
            },
            "minecraft:forest": {
                "grass_color":{"r":89,"g":145,"b":60},
                "foliage_color":{"r":59,"g":123,"b":43},
                "water_color":{"r":63,"g":118,"b":228},
                "temperature":0.7,"downfall":0.8
            },
            "minecraft:ocean": {
                "grass_color":{"r":124,"g":189,"b":107},
                "foliage_color":{"r":91,"g":171,"b":70},
                "water_color":{"r":63,"g":118,"b":228},
                "temperature":0.5,"downfall":0.5
            }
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

fn render(config: &RenderConfig) -> RgbImage {
    let chunks: Vec<ChunkRawData> = (0..CHUNKS)
        .flat_map(|cx| (0..CHUNKS).map(move |cz| chunk(cx, cz)))
        .collect();
    let outputs = render_region_chunks(
        &chunks,
        config,
        &palette(),
        &biome_palette(),
        &BiomeTintBlocks::empty(),
        &categories(),
    );
    let size = CHUNKS as u32 * TILE;
    let mut canvas = RgbImage::from_pixel(size, size, Rgb([10, 10, 10]));
    for (cx, cz, output) in outputs {
        let tile = image::load_from_memory(&output.png_data)
            .expect("valid tile")
            .to_rgb8();
        let x = (cx as u32 * TILE) as i64;
        let z = (cz as u32 * TILE) as i64;
        image::imageops::replace(&mut canvas, &tile, x, z);
    }
    canvas
}

fn main() {
    let out_dir = std::env::args()
        .nth(1)
        .unwrap_or_else(|| "demo_output".to_string());
    std::fs::create_dir_all(&out_dir).expect("create output dir");
    let out = Path::new(&out_dir);

    let start = std::time::Instant::now();
    let xaero = render(&RenderConfig::default());
    eprintln!("Xaero render: {:?}", start.elapsed());

    let mut satellite_config = RenderConfig {
        style: RenderStyle::Satellite,
        ..RenderConfig::default()
    };
    satellite_config.satellite.hillshade_strength = 0.65;
    satellite_config.satellite.ambient_occlusion = 0.35;
    satellite_config.satellite.block_outline = 0.0;
    satellite_config.satellite.height_smoothing = 1;
    satellite_config.satellite.micro_detail = 0.01;
    let start = std::time::Instant::now();
    let satellite = render(&satellite_config);
    eprintln!("Satellite render: {:?}", start.elapsed());

    let mut blocky_config = satellite_config.clone();
    blocky_config.satellite.height_smoothing = 0;
    let start = std::time::Instant::now();
    let blocky = render(&blocky_config);
    eprintln!("Satellite (raw heights) render: {:?}", start.elapsed());

    xaero.save(out.join("demo_xaero.png")).expect("save xaero");
    satellite
        .save(out.join("demo_satellite.png"))
        .expect("save satellite");
    blocky
        .save(out.join("demo_satellite_blocky.png"))
        .expect("save blocky satellite");

    let mut compare = RgbImage::new(xaero.width() * 2 + 8, xaero.height());
    image::imageops::replace(&mut compare, &xaero, 0, 0);
    image::imageops::replace(&mut compare, &satellite, (xaero.width() + 8) as i64, 0);
    compare
        .save(out.join("demo_compare.png"))
        .expect("save compare");

    println!(
        "Wrote {}/demo_xaero.png, demo_satellite.png, demo_satellite_blocky.png, demo_compare.png",
        out.display()
    );
}
