use crate::colors::{BlockCategories, BlockInfo, BlockPalette, BiomePalette, BiomeTintBlocks, Rgb, TintType};
use crate::nbt_parser::ChunkRawData;
use crate::shading::{depth_brightness, slope_brightness, ShadingConfig};
use crate::terrain::{extract_terrain_and_water, TerrainData};
use crate::waterflow::WaterflowData;
use serde::ser::{Serialize, SerializeSeq, Serializer};
use std::collections::HashMap;

/// Render configuration: shading, biome tint and water overlay.
pub struct RenderConfig {
    pub enable_shading: bool,
    pub enable_biome_tint: bool,
    pub enable_waterflow: bool,
    pub shading: ShadingConfig,
}

impl Default for RenderConfig {
    fn default() -> Self {
        RenderConfig {
            enable_shading: true,
            enable_biome_tint: true,
            enable_waterflow: true,
            shading: ShadingConfig::default(),
        }
    }
}

impl From<&crate::config::TilerConfig> for RenderConfig {
    fn from(cfg: &crate::config::TilerConfig) -> Self {
        RenderConfig {
            enable_shading: cfg.enable_shading,
            enable_biome_tint: cfg.enable_biome_tint,
            enable_waterflow: cfg.enable_waterflow,
            shading: cfg.shading.clone(),
        }
    }
}

/// Render result: PNG image bytes and terrain data JSON.
pub struct RenderOutput {
    pub png_data: Vec<u8>,
    pub terrain_json: String,
}

/// Immutable view over all chunks in a region, used for neighbour lookups.
struct RegionLookup<'a> {
    chunks: &'a [(TerrainData, WaterflowData)],
    index: &'a HashMap<(i32, i32), usize>,
}

impl<'a> RegionLookup<'a> {
    fn terrain_at(&self, global_x: i32, global_z: i32) -> Option<&'a TerrainData> {
        let chunk_x = global_x >> 4;
        let chunk_z = global_z >> 4;
        let idx = *self.index.get(&(chunk_x, chunk_z))?;
        Some(&self.chunks[idx].0)
    }

    fn biome_at(&self, global_x: i32, global_z: i32) -> Option<&'a str> {
        let terrain = self.terrain_at(global_x, global_z)?;
        let x = (global_x & 15) as usize;
        let z = (global_z & 15) as usize;
        let biome = &terrain.surface_biomes[x][z];
        if biome.is_empty() {
            None
        } else {
            Some(biome.as_str())
        }
    }

    fn effective_height_at(&self, global_x: i32, global_z: i32, palette: &BlockPalette) -> Option<f32> {
        let terrain = self.terrain_at(global_x, global_z)?;
        let x = (global_x & 15) as usize;
        let z = (global_z & 15) as usize;
        Some(effective_height(terrain, x, z, palette))
    }
}

fn effective_height(terrain: &TerrainData, x: usize, z: usize, palette: &BlockPalette) -> f32 {
    let info = palette.get_block_info(&terrain.surface_block_names[x][z]);
    terrain.heights[x][z] - if info.short { 1.0 } else { 0.0 }
}

fn default_tint(tint: TintType) -> Rgb {
    match tint {
        TintType::Grass => Rgb::new(145, 189, 89),
        TintType::Foliage => Rgb::new(119, 171, 47),
        TintType::Water => Rgb::new(63, 118, 228),
        TintType::None => Rgb::new(255, 255, 255),
    }
}

/// Average a biome tint over the centre and four cardinal neighbours, like
/// Xaero's 5-sample cross. Missing samples at region borders are skipped.
fn blended_tint(
    lookup: &RegionLookup,
    global_x: i32,
    global_z: i32,
    tint: TintType,
    biome_palette: &BiomePalette,
    blending: bool,
) -> Rgb {
    let offsets: &[(i32, i32)] = if blending {
        &[(0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)]
    } else {
        &[(0, 0)]
    };

    let mut r = 0u32;
    let mut g = 0u32;
    let mut b = 0u32;
    let mut count = 0u32;
    for (dx, dz) in offsets {
        if let Some(name) = lookup.biome_at(global_x + dx, global_z + dz) {
            if let Some(color) = biome_palette.get_color(name, tint) {
                r += color.r as u32;
                g += color.g as u32;
                b += color.b as u32;
                count += 1;
            }
        }
    }

    if count == 0 {
        biome_palette
            .get_color("minecraft:river", tint)
            .unwrap_or_else(|| default_tint(tint))
    } else {
        Rgb::new((r / count) as u8, (g / count) as u8, (b / count) as u8)
    }
}

fn tint_for_block(info: &BlockInfo, name: &str, tint_blocks: &BiomeTintBlocks) -> TintType {
    if info.tint != TintType::None {
        info.tint
    } else if tint_blocks.contains(name) {
        // Fallback for palettes generated before the `tint` field existed.
        TintType::Grass
    } else {
        TintType::None
    }
}

fn is_glowing(name: &str) -> bool {
    matches!(
        name,
        "minecraft:lava"
            | "minecraft:glowstone"
            | "minecraft:sea_lantern"
            | "minecraft:shroomlight"
            | "minecraft:magma_block"
            | "minecraft:jack_o_lantern"
            | "minecraft:redstone_lamp"
            | "minecraft:campfire"
            | "minecraft:fire"
            | "minecraft:torch"
            | "minecraft:lantern"
    )
}

fn render_column(
    terrain: &TerrainData,
    x: usize,
    z: usize,
    global_x: i32,
    global_z: i32,
    lookup: &RegionLookup,
    config: &RenderConfig,
    block_palette: &BlockPalette,
    biome_palette: &BiomePalette,
    biome_tint_blocks: &BiomeTintBlocks,
) -> Rgb {
    let name = &terrain.surface_block_names[x][z];
    let info = block_palette.get_block_info(name);
    let is_air = name == "minecraft:air" || name.is_empty();

    // Xaero's VOID colour for columns with no opaque block.
    let mut color = if is_air { Rgb::new(10, 10, 10) } else { info.color };
    if config.enable_biome_tint {
        let tint = tint_for_block(&info, name, biome_tint_blocks);
        if tint != TintType::None {
            let biome_color = blended_tint(
                lookup,
                global_x,
                global_z,
                tint,
                biome_palette,
                config.shading.biome_blending,
            );
            color = color.tinted(biome_color);
        }
    }

    let mut brightness = (1.0f32, 1.0f32, 1.0f32);
    let glowing = is_glowing(name);
    if config.enable_shading && !is_air {
        let slopes = config.shading.terrain_slopes;
        // Xaero skips depth shading for glowing blocks such as lava.
        let depth = if config.shading.terrain_depth && !glowing {
            depth_brightness(terrain.heights[x][z], slopes)
        } else {
            1.0
        };
        let current = effective_height(terrain, x, z, block_palette);
        // Xaero leaves the slope unknown (no directional light) when the
        // northern neighbours are not available, e.g. at region borders.
        let slope = match (
            lookup.effective_height_at(global_x, global_z - 1, block_palette),
            lookup.effective_height_at(global_x - 1, global_z - 1, block_palette),
        ) {
            (Some(north), Some(north_west)) => {
                let vertical = (current - north).round() as i32;
                let diagonal = (current - north_west).round() as i32;
                slope_brightness(
                    vertical,
                    diagonal,
                    slopes,
                    config.shading.shadow(),
                    glowing,
                )
            }
            _ => (1.0, 1.0, 1.0),
        };
        brightness = (slope.0 * depth, slope.1 * depth, slope.2 * depth);
    }

    let mut result = Rgb::new(
        (color.r as f32 * brightness.0).clamp(0.0, 255.0) as u8,
        (color.g as f32 * brightness.1).clamp(0.0, 255.0) as u8,
        (color.b as f32 * brightness.2).clamp(0.0, 255.0) as u8,
    );

    // Overlay pass: Xaero blends water/lava on top of the base colour using
    // the sprite alpha for the first overlay and `base * (1 - alpha)`.
    if config.enable_waterflow && terrain.water_depth[x][z] > 0 {
        let overlay_name = if terrain.overlay_block[x][z].is_empty() {
            "minecraft:water"
        } else {
            terrain.overlay_block[x][z].as_str()
        };
        let overlay = block_palette.get_block_info(overlay_name);
        let overlay_color = if config.enable_biome_tint {
            let tint = tint_for_block(&overlay, overlay_name, biome_tint_blocks);
            if tint != TintType::None {
                let biome_color = blended_tint(
                    lookup,
                    global_x,
                    global_z,
                    tint,
                    biome_palette,
                    config.shading.biome_blending,
                );
                overlay.color.tinted(biome_color)
            } else {
                overlay.color
            }
        } else {
            overlay.color
        };

        let alpha = if overlay.alpha > 0 { overlay.alpha } else { 191 } as f32 / 255.0;
        // Xaero's first overlay is lit by the full surface light, so its
        // intensity is just the sprite alpha. Depth only dims later overlays.
        let intensity = alpha;
        let base_factor = 1.0 - alpha;
        // The seabed is lit by the light that survives the water column.
        // Combined block light under water is normally 0, giving 9/24.
        let base_light = 9.0 / 24.0;
        result = Rgb::new(
            (result.r as f32 * base_factor * base_light + overlay_color.r as f32 * intensity)
                .clamp(0.0, 255.0) as u8,
            (result.g as f32 * base_factor * base_light + overlay_color.g as f32 * intensity)
                .clamp(0.0, 255.0) as u8,
            (result.b as f32 * base_factor * base_light + overlay_color.b as f32 * intensity)
                .clamp(0.0, 255.0) as u8,
        );
    }

    result
}

/// Render a single chunk to PNG and terrain JSON.
pub fn render_chunk(
    chunk: &ChunkRawData,
    config: &RenderConfig,
    block_palette: &BlockPalette,
    biome_palette: &BiomePalette,
    biome_tint_blocks: &BiomeTintBlocks,
    categories: &BlockCategories,
) -> RenderOutput {
    render_region_chunks(
        std::slice::from_ref(chunk),
        config,
        block_palette,
        biome_palette,
        biome_tint_blocks,
        categories,
    )
    .pop()
    .map(|(_, _, output)| output)
    .expect("single chunk render must produce one output")
}

/// Scale 16×16 color grid to 256×256 PNG image bytes.
fn render_to_png(colors: &[[Rgb; 16]; 16]) -> Vec<u8> {
    use image::codecs::png::{CompressionType, FilterType, PngEncoder};
    use image::ImageEncoder;

    let scale: u32 = 16;
    let size = 16 * scale;
    let mut raw = Vec::with_capacity((size * size * 3) as usize);

    for (z, _) in colors[0].iter().enumerate() {
        let mut row = Vec::with_capacity((size * 3) as usize);
        for color in colors.iter().map(|column| column[z]) {
            for _ in 0..scale {
                row.extend_from_slice(&[color.r, color.g, color.b]);
            }
        }
        for _ in 0..scale {
            raw.extend_from_slice(&row);
        }
    }

    let mut buf = Vec::new();
    let encoder = PngEncoder::new_with_quality(
        std::io::Cursor::new(&mut buf),
        CompressionType::Fast,
        FilterType::NoFilter,
    );
    encoder
        .write_image(&raw, size, size, image::ExtendedColorType::Rgb8)
        .expect("PNG encode failed");
    buf
}

struct GridRow<'a, T> {
    data: &'a [[T; 16]; 16],
    z: usize,
}

impl<T: Serialize> Serialize for GridRow<'_, T> {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: Serializer,
    {
        let mut seq = serializer.serialize_seq(Some(16))?;
        for row in self.data {
            seq.serialize_element(&row[self.z])?;
        }
        seq.end()
    }
}

struct Grid2D<'a, T> {
    data: &'a [[T; 16]; 16],
}

impl<T: Serialize> Serialize for Grid2D<'_, T> {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: Serializer,
    {
        let mut seq = serializer.serialize_seq(Some(16))?;
        for z in 0..16 {
            seq.serialize_element(&GridRow { data: self.data, z })?;
        }
        seq.end()
    }
}

#[derive(serde::Serialize)]
struct TerrainJson<'a> {
    heights: Grid2D<'a, f32>,
    top_heights: Grid2D<'a, f32>,
    block_ids: Grid2D<'a, u16>,
    block_names: Grid2D<'a, String>,
    biomes: Grid2D<'a, String>,
    has_caves: Grid2D<'a, bool>,
    water_map: Grid2D<'a, bool>,
    water_depth: Grid2D<'a, u8>,
    overlay_block: Grid2D<'a, String>,
    num_waterfalls: usize,
    num_rivers: usize,
    min_height: i16,
    max_height: i16,
}

/// Build JSON string with terrain heights, block IDs/names, biomes, caves, water data.
fn build_terrain_json(terrain: &TerrainData, waterflow: &WaterflowData) -> String {
    let payload = TerrainJson {
        heights: Grid2D { data: &terrain.heights },
        top_heights: Grid2D {
            data: &terrain.top_heights,
        },
        block_ids: Grid2D {
            data: &terrain.surface_blocks,
        },
        block_names: Grid2D {
            data: &terrain.surface_block_names,
        },
        biomes: Grid2D {
            data: &terrain.surface_biomes,
        },
        has_caves: Grid2D {
            data: &terrain.has_caves,
        },
        water_map: Grid2D {
            data: &waterflow.water_map,
        },
        water_depth: Grid2D {
            data: &terrain.water_depth,
        },
        overlay_block: Grid2D {
            data: &terrain.overlay_block,
        },
        num_waterfalls: waterflow.waterfalls.len(),
        num_rivers: waterflow.rivers.len(),
        min_height: terrain.min_height,
        max_height: terrain.max_height,
    };
    serde_json::to_string(&payload).expect("terrain JSON serialization failed")
}

/// Render multiple chunks, sharing neighbour heights and biomes across borders.
pub fn render_region_chunks(
    chunks: &[ChunkRawData],
    config: &RenderConfig,
    block_palette: &BlockPalette,
    biome_palette: &BiomePalette,
    biome_tint_blocks: &BiomeTintBlocks,
    categories: &BlockCategories,
) -> Vec<(i32, i32, RenderOutput)> {
    use rayon::prelude::*;

    let mut chunk_map: HashMap<(i32, i32), usize> = HashMap::new();
    for (i, chunk) in chunks.iter().enumerate() {
        chunk_map.insert((chunk.chunk_x, chunk.chunk_z), i);
    }

    let prepared: Vec<_> = chunks
        .par_iter()
        .map(|chunk| extract_terrain_and_water(chunk, categories))
        .collect();
    let lookup = RegionLookup {
        chunks: &prepared,
        index: &chunk_map,
    };

    chunks
        .par_iter()
        .enumerate()
        .map(|(idx, chunk)| {
            let (terrain, waterflow) = &prepared[idx];
            let mut colors = [[Rgb::new(0, 0, 0); 16]; 16];
            for x in 0..16 {
                for z in 0..16 {
                    let global_x = chunk.chunk_x * 16 + x as i32;
                    let global_z = chunk.chunk_z * 16 + z as i32;
                    colors[x][z] = render_column(
                        terrain,
                        x,
                        z,
                        global_x,
                        global_z,
                        &lookup,
                        config,
                        block_palette,
                        biome_palette,
                        biome_tint_blocks,
                    );
                }
            }

            let output = RenderOutput {
                png_data: render_to_png(&colors),
                terrain_json: build_terrain_json(terrain, waterflow),
            };
            (chunk.chunk_x, chunk.chunk_z, output)
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::nbt_parser::{BiomeEntry, BlockEntry};
    use std::collections::HashSet;

    fn categories() -> BlockCategories {
        BlockCategories {
            water: HashSet::from(["minecraft:water".to_string(), "minecraft:lava".to_string()]),
            air: HashSet::from(["minecraft:air".to_string()]),
            plant: HashSet::new(),
        }
    }

    fn flat_chunk(block: &str, biome: &str) -> ChunkRawData {
        let mut blocks = Vec::new();
        let mut biomes = Vec::new();
        for x in 0..16 {
            for z in 0..16 {
                blocks.push(BlockEntry {
                    local_x: x,
                    local_z: z,
                    y: 63,
                    block_name: block.to_string(),
                });
                biomes.push(BiomeEntry {
                    local_x: x,
                    y: 63,
                    local_z: z,
                    biome_name: biome.to_string(),
                });
            }
        }
        ChunkRawData {
            chunk_x: 0,
            chunk_z: 0,
            blocks,
            biomes,
            data_version: 0,
            incomplete: false,
        }
    }

    fn palette() -> BlockPalette {
        BlockPalette::from_json(
            r#"{
                "minecraft:grass_block": {"r":150,"g":150,"b":150,"a":255,"tint":"grass","short":false},
                "minecraft:sand": {"r":218,"g":205,"b":161,"a":255,"tint":"none","short":false},
                "minecraft:water": {"r":179,"g":179,"b":179,"a":180,"tint":"water","short":false}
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
                "minecraft:ocean": {
                    "grass_color":{"r":124,"g":189,"b":107},
                    "foliage_color":{"r":91,"g":171,"b":70},
                    "water_color":{"r":63,"g":118,"b":228},
                    "temperature":0.5,"downfall":0.5
                }
            }"#,
        )
    }

    #[test]
    fn render_to_png_scales_each_block_to_16x16() {
        let mut colors = [[Rgb::new(0, 0, 0); 16]; 16];
        colors[0][0] = Rgb::new(255, 0, 0);
        colors[15][15] = Rgb::new(0, 255, 0);

        let png = render_to_png(&colors);
        let image = image::load_from_memory(&png).expect("valid PNG").to_rgb8();

        assert_eq!(image.dimensions(), (256, 256));
        assert_eq!(image.get_pixel(0, 0), &image::Rgb([255, 0, 0]));
        assert_eq!(image.get_pixel(15, 15), &image::Rgb([255, 0, 0]));
        assert_eq!(image.get_pixel(16, 0), &image::Rgb([0, 0, 0]));
        assert_eq!(image.get_pixel(240, 240), &image::Rgb([0, 255, 0]));
        assert_eq!(image.get_pixel(255, 255), &image::Rgb([0, 255, 0]));
    }

    #[test]
    fn flat_grass_uses_xaero_tint_and_lighting() {
        let chunk = flat_chunk("minecraft:grass_block", "minecraft:plains");
        let output = render_chunk(
            &chunk,
            &RenderConfig::default(),
            &palette(),
            &biome_palette(),
            &BiomeTintBlocks::empty(),
            &categories(),
        );
        let image = image::load_from_memory(&output.png_data).expect("valid PNG").to_rgb8();
        // texture 150 * plains grass 145/189/89; a lone chunk has no northern
        // neighbours, so Xaero leaves the slope unknown (no directional light).
        assert_eq!(image.get_pixel(0, 0), &image::Rgb([85, 111, 52]));
    }

    #[test]
    fn region_render_uses_neighbour_heights_for_slope_lighting() {
        let chunk = flat_chunk("minecraft:grass_block", "minecraft:plains");
        let mut north = flat_chunk("minecraft:grass_block", "minecraft:plains");
        north.chunk_z = -1;

        let outputs = render_region_chunks(
            &[chunk, north],
            &RenderConfig::default(),
            &palette(),
            &biome_palette(),
            &BiomeTintBlocks::empty(),
            &categories(),
        );
        let output = outputs
            .iter()
            .find(|(cx, cz, _)| *cx == 0 && *cz == 0)
            .map(|(_, _, output)| output)
            .expect("chunk 0,0 rendered");
        let image = image::load_from_memory(&output.png_data).expect("valid PNG").to_rgb8();

        // The north neighbour makes this a flat surface, so Xaero's flat light
        // (1.1714) applies instead of the unknown-slope brightness (1.0).
        assert_eq!(image.get_pixel(128, 128), &image::Rgb([99, 130, 60]));
    }

    #[test]
    fn water_overlay_uses_biome_water_tint() {
        let mut chunk = flat_chunk("minecraft:sand", "minecraft:ocean");
        for block in &mut chunk.blocks {
            if block.local_x == 0 && block.local_z == 0 {
                block.y = 50;
            }
        }
        for y in 51..=62 {
            chunk.blocks.push(BlockEntry {
                local_x: 0,
                local_z: 0,
                y,
                block_name: "minecraft:water".to_string(),
            });
        }
        let output = render_chunk(
            &chunk,
            &RenderConfig::default(),
            &palette(),
            &biome_palette(),
            &BiomeTintBlocks::empty(),
            &categories(),
        );
        let image = image::load_from_memory(&output.png_data).expect("valid PNG").to_rgb8();
        let pixel = image.get_pixel(0, 0);
        assert!(pixel[2] > pixel[0], "water tint must make the pixel blue: {pixel:?}");
    }

    #[test]
    fn terrain_json_keeps_z_x_order() {
        let mut terrain = TerrainData {
            heights: [[0.0; 16]; 16],
            top_heights: [[0.0; 16]; 16],
            surface_blocks: [[0; 16]; 16],
            surface_block_names: std::array::from_fn(|_| std::array::from_fn(|_| String::new())),
            has_caves: [[false; 16]; 16],
            surface_biomes: std::array::from_fn(|_| std::array::from_fn(|_| String::new())),
            water_depth: [[0; 16]; 16],
            overlay_block: std::array::from_fn(|_| std::array::from_fn(|_| String::new())),
            water_top: [[0.0; 16]; 16],
            min_height: 0,
            max_height: 0,
        };
        terrain.heights[1][2] = 42.0;
        terrain.top_heights[1][2] = 44.0;
        terrain.surface_blocks[1][2] = 7;
        terrain.surface_block_names[1][2] = "stone".to_string();
        terrain.surface_biomes[1][2] = "plains".to_string();
        terrain.has_caves[1][2] = true;
        terrain.water_depth[1][2] = 2;

        let mut waterflow = WaterflowData {
            rivers: Vec::new(),
            waterfalls: Vec::new(),
            water_map: [[false; 16]; 16],
        };
        waterflow.water_map[1][2] = true;

        let value: serde_json::Value =
            serde_json::from_str(&build_terrain_json(&terrain, &waterflow)).expect("valid JSON");

        assert_eq!(value["heights"][2][1], 42.0);
        assert_eq!(value["top_heights"][2][1], 44.0);
        assert_eq!(value["block_ids"][2][1], 7);
        assert_eq!(value["block_names"][2][1], "stone");
        assert_eq!(value["biomes"][2][1], "plains");
        assert_eq!(value["has_caves"][2][1], true);
        assert_eq!(value["water_map"][2][1], true);
        assert_eq!(value["water_depth"][2][1], 2);
        assert_eq!(value["num_waterfalls"], 0);
        assert_eq!(value["num_rivers"], 0);
    }
}
