use crate::colors::{BlockCategories, BlockPalette, BiomePalette, Rgb};
use crate::nbt_parser::ChunkRawData;
use crate::shading::{apply_shading, compute_normals, EdgeHeights, ShadingConfig};
use crate::terrain::extract_terrain_and_water;
use crate::waterflow::WaterflowData;
use serde::ser::{Serialize, SerializeSeq, Serializer};

/// Render configuration: shading, biome tint, water overlay, and waterflow.
pub struct RenderConfig {
    pub enable_shading: bool,
    pub enable_biome_tint: bool,
    pub enable_waterflow: bool,
    pub shading: ShadingConfig,
    pub water_overlay_color: Rgb,
    pub water_overlay_blend: f32,
    pub biome_tint_blend: f32,
}

impl Default for RenderConfig {
    /// Default render config: shading/biome/waterflow on, blue water overlay at 75%.
    fn default() -> Self {
        RenderConfig {
            enable_shading: true,
            enable_biome_tint: true,
            enable_waterflow: true,
            shading: ShadingConfig::default(),
            water_overlay_color: Rgb::new(40, 100, 220),
            water_overlay_blend: 0.75,
            biome_tint_blend: 0.55,
        }
    }
}

impl From<&crate::config::TilerConfig> for RenderConfig {
    /// Convert `TilerConfig` to `RenderConfig`.
    fn from(cfg: &crate::config::TilerConfig) -> Self {
        let c = cfg.water_overlay_color;
        RenderConfig {
            enable_shading: cfg.enable_shading,
            enable_biome_tint: cfg.enable_biome_tint,
            enable_waterflow: cfg.enable_waterflow,
            shading: cfg.shading.clone(),
            water_overlay_color: Rgb::new(c[0], c[1], c[2]),
            water_overlay_blend: cfg.water_overlay_blend,
            biome_tint_blend: cfg.biome_tint_blend,
        }
    }
}

/// Render result: PNG image bytes and terrain data JSON.
pub struct RenderOutput {
    pub png_data: Vec<u8>,
    pub terrain_json: String,
}

/// Compute final surface colors: block color + biome tint + water overlay.
fn build_surface_colors(
    terrain: &crate::terrain::TerrainData,
    waterflow: &WaterflowData,
    block_palette: &BlockPalette,
    biome_palette: &BiomePalette,
    biome_tint_blocks: &crate::colors::BiomeTintBlocks,
    config: &RenderConfig,
) -> [[Rgb; 16]; 16] {
    let mut colors = [[Rgb::new(0, 0, 0); 16]; 16];

    for x in 0..16 {
        for z in 0..16 {
            let block_name = &terrain.surface_block_names[x][z];
            let mut color = block_palette.get_block_color(block_name);

            // Biome tint (only for non-water blocks; water overlay applied after)
            if config.enable_biome_tint
                && !terrain.surface_biomes[x][z].is_empty()
                && biome_tint_blocks.contains(block_name)
            {
                let biome_color = biome_palette.get_biome_color(&terrain.surface_biomes[x][z]);
                color = color.blend(&biome_color, config.biome_tint_blend);
            }

            // Water overlay: blue tint on any column containing water.
            // Shows underwater terrain through the tint, revealing topography.
            if waterflow.water_map[x][z] && config.enable_waterflow {
                color = color.blend(&config.water_overlay_color, config.water_overlay_blend);
            }

            colors[x][z] = color;
        }
    }

    colors
}

/// Render single chunk to PNG and JSON (no edge neighbor data).
pub fn render_chunk(
    chunk: &ChunkRawData,
    config: &RenderConfig,
    block_palette: &BlockPalette,
    biome_palette: &BiomePalette,
    biome_tint_blocks: &crate::colors::BiomeTintBlocks,
    categories: &BlockCategories,
) -> RenderOutput {
    render_chunk_with_edges(chunk, config, block_palette, biome_palette, biome_tint_blocks, categories, None)
}

/// Render chunk with optional neighbor edge heights for seamless borders.
///
/// Extracts terrain, computes waterflow, builds surface colors,
/// applies shading, produces PNG and terrain JSON.
pub fn render_chunk_with_edges(
    chunk: &ChunkRawData,
    config: &RenderConfig,
    block_palette: &BlockPalette,
    biome_palette: &BiomePalette,
    biome_tint_blocks: &crate::colors::BiomeTintBlocks,
    categories: &BlockCategories,
    edge_heights: Option<&EdgeHeights>,
) -> RenderOutput {
    let (terrain, waterflow) = extract_terrain_and_water(chunk, categories);
    render_prepared(
        &terrain,
        &waterflow,
        config,
        block_palette,
        biome_palette,
        biome_tint_blocks,
        edge_heights,
    )
}

/// Render already-extracted terrain, reusing it for neighbors and shading.
fn render_prepared(
    terrain: &crate::terrain::TerrainData,
    waterflow: &WaterflowData,
    config: &RenderConfig,
    block_palette: &BlockPalette,
    biome_palette: &BiomePalette,
    biome_tint_blocks: &crate::colors::BiomeTintBlocks,
    edge_heights: Option<&EdgeHeights>,
) -> RenderOutput {
    let mut colors = build_surface_colors(terrain, waterflow, block_palette, biome_palette, biome_tint_blocks, config);

    if config.enable_shading {
        let normals = compute_normals(&terrain.heights, config.shading.height_exaggeration, edge_heights);
        colors = apply_shading(&colors, &normals, &terrain.has_caves, &config.shading);
    }

    let png_data = render_to_png(&colors);
    let terrain_json = build_terrain_json(terrain, waterflow);

    RenderOutput {
        png_data,
        terrain_json,
    }
}

/// Scale 16×16 color grid to 256×256 PNG image bytes.
fn render_to_png(colors: &[[Rgb; 16]; 16]) -> Vec<u8> {
    use image::codecs::png::{CompressionType, FilterType, PngEncoder};
    use image::ImageEncoder;

    let scale: u32 = 16;
    let size = 16 * scale;
    let mut raw = Vec::with_capacity((size * size * 3) as usize);

    // Build one scaled row per source row, then repeat it vertically.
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
    block_ids: Grid2D<'a, u16>,
    block_names: Grid2D<'a, String>,
    biomes: Grid2D<'a, String>,
    has_caves: Grid2D<'a, bool>,
    water_map: Grid2D<'a, bool>,
    num_waterfalls: usize,
    num_rivers: usize,
    min_height: i16,
    max_height: i16,
}

/// Build JSON string with terrain heights, block IDs/names, biomes, caves, water data.
fn build_terrain_json(
    terrain: &crate::terrain::TerrainData,
    waterflow: &WaterflowData,
) -> String {
    let payload = TerrainJson {
        heights: Grid2D { data: &terrain.heights },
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
        num_waterfalls: waterflow.waterfalls.len(),
        num_rivers: waterflow.rivers.len(),
        min_height: terrain.min_height,
        max_height: terrain.max_height,
    };
    serde_json::to_string(&payload).expect("terrain JSON serialization failed")
}

/// Render multiple chunks with neighbor-aware edge blending.
///
/// Extracts terrain, builds edge heights from adjacent chunks,
/// renders in parallel using rayon.
pub fn render_region_chunks(
    chunks: &[ChunkRawData],
    config: &RenderConfig,
    block_palette: &BlockPalette,
    biome_palette: &BiomePalette,
    biome_tint_blocks: &crate::colors::BiomeTintBlocks,
    categories: &BlockCategories,
) -> Vec<(i32, i32, RenderOutput)> {
    use rayon::prelude::*;
    use std::collections::HashMap;

    // Build chunk index for neighbor lookup
    let mut chunk_map: HashMap<(i32, i32), usize> = HashMap::new();
    for (i, chunk) in chunks.iter().enumerate() {
        chunk_map.insert((chunk.chunk_x, chunk.chunk_z), i);
    }

    // Extract terrain and waterflow once; the render pass and neighbor edges
    // both reuse these results instead of recomputing them per chunk.
    let prepared: Vec<_> = chunks
        .par_iter()
        .map(|chunk| extract_terrain_and_water(chunk, categories))
        .collect();

    chunks
        .par_iter()
        .enumerate()
        .map(|(idx, chunk)| {
            let (terrain, waterflow) = &prepared[idx];
            let cx = chunk.chunk_x;
            let cz = chunk.chunk_z;

            let left = chunk_map.get(&(cx - 1, cz)).map(|&i| {
                let mut edge = [0.0f32; 16];
                edge.copy_from_slice(&prepared[i].0.heights[15]);
                edge
            });
            let right = chunk_map.get(&(cx + 1, cz)).map(|&i| {
                let mut edge = [0.0f32; 16];
                edge.copy_from_slice(&prepared[i].0.heights[0]);
                edge
            });
            let top = chunk_map.get(&(cx, cz - 1)).map(|&i| {
                let mut edge = [0.0f32; 16];
                for (x, value) in edge.iter_mut().enumerate() {
                    *value = prepared[i].0.heights[x][15];
                }
                edge
            });
            let bottom = chunk_map.get(&(cx, cz + 1)).map(|&i| {
                let mut edge = [0.0f32; 16];
                for (x, value) in edge.iter_mut().enumerate() {
                    *value = prepared[i].0.heights[x][0];
                }
                edge
            });

            let edge = EdgeHeights {
                left,
                right,
                top,
                bottom,
            };
            let output = render_prepared(
                terrain,
                waterflow,
                config,
                block_palette,
                biome_palette,
                biome_tint_blocks,
                Some(&edge),
            );
            (chunk.chunk_x, chunk.chunk_z, output)
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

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
    fn terrain_json_keeps_z_x_order() {
        use crate::terrain::TerrainData;
        use crate::waterflow::WaterflowData;

        let mut terrain = TerrainData {
            heights: [[0.0; 16]; 16],
            surface_blocks: [[0; 16]; 16],
            surface_block_names: std::array::from_fn(|_| std::array::from_fn(|_| String::new())),
            has_caves: [[false; 16]; 16],
            surface_biomes: std::array::from_fn(|_| std::array::from_fn(|_| String::new())),
            min_height: 0,
            max_height: 0,
        };
        terrain.heights[1][2] = 42.0;
        terrain.surface_blocks[1][2] = 7;
        terrain.surface_block_names[1][2] = "stone".to_string();
        terrain.surface_biomes[1][2] = "plains".to_string();
        terrain.has_caves[1][2] = true;

        let mut waterflow = WaterflowData {
            rivers: Vec::new(),
            waterfalls: Vec::new(),
            water_map: [[false; 16]; 16],
        };
        waterflow.water_map[1][2] = true;

        let value: serde_json::Value =
            serde_json::from_str(&build_terrain_json(&terrain, &waterflow)).expect("valid JSON");

        assert_eq!(value["heights"][2][1], 42.0);
        assert_eq!(value["block_ids"][2][1], 7);
        assert_eq!(value["block_names"][2][1], "stone");
        assert_eq!(value["biomes"][2][1], "plains");
        assert_eq!(value["has_caves"][2][1], true);
        assert_eq!(value["water_map"][2][1], true);
        assert_eq!(value["num_waterfalls"], 0);
        assert_eq!(value["num_rivers"], 0);
    }
}
