use crate::colors::BlockCategories;
use crate::nbt_parser::{BiomeEntry, BlockEntry, ChunkRawData};
use crate::waterflow::{find_water_from_maps, WaterflowData};
use std::collections::HashMap;

/// Extracted surface terrain for a 16×16 chunk column.
///
/// Includes height map, surface block IDs/names, cave flags, biomes, and height range.
#[derive(Debug, Clone)]
pub struct TerrainData {
    /// Y of the opaque surface block (sea bed for water columns, world bottom for air).
    pub heights: [[f32; 16]; 16],
    /// Highest visible overlay (water surface), or `heights` when there is none.
    pub top_heights: [[f32; 16]; 16],
    pub surface_blocks: [[u16; 16]; 16],
    pub surface_block_names: [[String; 16]; 16],
    pub has_caves: [[bool; 16]; 16],
    pub surface_biomes: [[String; 16]; 16],
    /// Number of overlay blocks (water/lava) above the opaque surface, capped at 15.
    pub water_depth: [[u8; 16]; 16],
    /// Topmost overlay block name (water or lava), empty when there is none.
    pub overlay_block: [[String; 16]; 16],
    pub water_top: [[f32; 16]; 16],
    pub min_height: i16,
    pub max_height: i16,
}

/// Create a 16x16 grid of empty `String`s.
fn empty_string_grid() -> [[String; 16]; 16] {
    std::array::from_fn(|_| std::array::from_fn(|_| String::new()))
}

/// Extract surface terrain data from a raw chunk.
///
/// Finds highest non-air, non-plant, non-water block per column (using `categories`).
/// Detects caves (≥4 consecutive air below surface), builds biome map.
pub fn extract_terrain(chunk: &ChunkRawData, categories: &BlockCategories) -> TerrainData {
    let mut water_map = [[false; 16]; 16];
    let mut water_heights = [[-100.0f32; 16]; 16];
    extract_terrain_with_water(chunk, categories, &mut water_map, &mut water_heights)
}

/// Extract terrain and waterflow data in one pass over the chunk blocks.
pub fn extract_terrain_and_water(
    chunk: &ChunkRawData,
    categories: &BlockCategories,
) -> (TerrainData, WaterflowData) {
    let mut water_map = [[false; 16]; 16];
    let mut water_heights = [[-100.0f32; 16]; 16];
    let terrain = extract_terrain_with_water(chunk, categories, &mut water_map, &mut water_heights);
    (terrain, find_water_from_maps(water_map, water_heights))
}

fn extract_terrain_with_water(
    chunk: &ChunkRawData,
    categories: &BlockCategories,
    water_map: &mut [[bool; 16]; 16],
    water_heights: &mut [[f32; 16]; 16],
) -> TerrainData {
    // Build Y-sorted index of blocks per column (x, z)
    let mut columns: [[Vec<&BlockEntry>; 16]; 16] =
        std::array::from_fn(|_| std::array::from_fn(|_| Vec::new()));

    for block in &chunk.blocks {
        columns[block.local_x as usize][block.local_z as usize].push(block);
        if categories.water.contains(&block.block_name) {
            let x = block.local_x as usize;
            let z = block.local_z as usize;
            let y = block.y as f32;
            if y > water_heights[x][z] {
                water_heights[x][z] = y;
                water_map[x][z] = true;
            }
        }
    }

    // Sort each column by Y descending
    for row in &mut columns {
        for col in row {
            col.sort_unstable_by_key(|a| std::cmp::Reverse(a.y));
        }
    }

    // Build heightmap and biome maps
    let bottom_y = chunk.blocks.iter().map(|b| b.y).min().unwrap_or(-64) as f32;
    let mut heights = [[bottom_y; 16]; 16];
    let mut top_heights = [[bottom_y; 16]; 16];
    let mut water_depth = [[0u8; 16]; 16];
    let mut overlay_block = empty_string_grid();
    let mut water_top = [[f32::MIN; 16]; 16];
    let mut surface_blocks = [[0u16; 16]; 16];
    let mut surface_block_names = empty_string_grid();
    let mut has_caves = [[false; 16]; 16];
    let mut surface_biomes = empty_string_grid();

    // Group biomes by column; the surface Y selects the right 4x4x4 cell.
    let mut biome_columns: [[Vec<&BiomeEntry>; 16]; 16] =
        std::array::from_fn(|_| std::array::from_fn(|_| Vec::new()));
    for biome in &chunk.biomes {
        biome_columns[biome.local_x as usize][biome.local_z as usize].push(biome);
    }

    // Pre-compute block name → ID mapping
    let mut block_ids: HashMap<&str, u16> = HashMap::new();
    {
        let mut id_counter = 10u16;
        for block in &chunk.blocks {
            let key: &str = block.block_name.as_str();
            if !block_ids.contains_key(key) {
                block_ids.insert(key, id_counter);
                id_counter += 1;
            }
        }
    }

    for x in 0..16usize {
        for z in 0..16usize {
            let blocks = &columns[x][z];
            let mut found_surface = false;

            // Scan top-down like Xaero: water above the first opaque block is an
            // overlay, and the opaque block itself is the map base.
            for block in blocks.iter() {
                if categories.water.contains(&block.block_name) {
                    if !found_surface {
                        if water_depth[x][z] == 0 {
                            overlay_block[x][z] = block.block_name.clone();
                        }
                        water_depth[x][z] = water_depth[x][z].saturating_add(1).min(15);
                        water_top[x][z] = water_top[x][z].max(block.y as f32);
                    }
                    continue;
                }
                if categories.air.contains(&block.block_name) || categories.plant.contains(&block.block_name) {
                    continue;
                }

                let id = block_ids.get(block.block_name.as_str()).copied().unwrap_or(0);
                surface_blocks[x][z] = id;
                surface_block_names[x][z] = block.block_name.clone();
                heights[x][z] = block.y as f32;
                found_surface = true;

                // Cave detection: check for >4 consecutive air blocks below surface.
                let mut air_count = 0i32;
                for b in blocks.iter().rev() {
                    if b.y < block.y {
                        if categories.air.contains(&b.block_name) {
                            air_count += 1;
                            if air_count > 4 {
                                has_caves[x][z] = true;
                                break;
                            }
                        } else {
                            air_count = 0;
                        }
                    }
                }
                break;
            }

            if !found_surface {
                // Xaero keeps the base as air (VOID colour) for all-water columns.
                surface_block_names[x][z] = "minecraft:air".to_string();
                heights[x][z] = bottom_y;
            }
            top_heights[x][z] = water_top[x][z].max(heights[x][z]);

            // Use the biome at the visible top (water surface or land surface),
            // not the first section, which may be an underground cave biome.
            let target_y = top_heights[x][z].round() as i32;
            if let Some(entry) = biome_columns[x][z]
                .iter()
                .min_by_key(|entry| (entry.y as i32 - target_y).abs())
            {
                surface_biomes[x][z] = entry.biome_name.clone();
            }
        }
    }

    let min_h = heights.iter()
        .flat_map(|r| r.iter())
        .cloned()
        .fold(f32::MAX, f32::min) as i16;
    let max_h = heights.iter()
        .flat_map(|r| r.iter())
        .cloned()
        .fold(f32::MIN, f32::max) as i16;

    TerrainData {
        heights,
        top_heights,
        surface_blocks,
        surface_block_names,
        has_caves,
        surface_biomes,
        water_depth,
        overlay_block,
        water_top,
        min_height: if min_h == i16::MAX { 0 } else { min_h },
        max_height: if max_h == i16::MIN { 0 } else { max_h },
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::nbt_parser::BiomeEntry;
    use crate::waterflow::find_water;
    use std::collections::HashSet;

    fn categories() -> BlockCategories {
        BlockCategories {
            water: HashSet::from(["water".to_string()]),
            air: HashSet::from(["air".to_string()]),
            plant: HashSet::new(),
        }
    }

    #[test]
    fn combined_extraction_matches_separate_water_pass() {
        let chunk = ChunkRawData {
            chunk_x: 0,
            chunk_z: 0,
            blocks: vec![
                BlockEntry {
                    local_x: 0,
                    local_z: 0,
                    y: 64,
                    block_name: "stone".to_string(),
                },
                BlockEntry {
                    local_x: 0,
                    local_z: 0,
                    y: 63,
                    block_name: "water".to_string(),
                },
                BlockEntry {
                    local_x: 1,
                    local_z: 0,
                    y: 65,
                    block_name: "water".to_string(),
                },
            ],
            biomes: vec![BiomeEntry {
                local_x: 0,
                y: 64,
                local_z: 0,
                biome_name: "plains".to_string(),
            }],
            data_version: 0,
            incomplete: false,
        };
        let categories = categories();

        let (terrain, waterflow) = extract_terrain_and_water(&chunk, &categories);
        let expected = find_water(&chunk, &categories);

        assert_eq!(terrain.surface_block_names[0][0], "stone");
        assert_eq!(terrain.surface_biomes[0][0], "plains");
        assert_eq!(terrain.heights[0][0], 64.0);
        assert_eq!(terrain.water_depth[0][0], 0);
        assert_eq!(terrain.surface_block_names[1][0], "minecraft:air");
        assert_eq!(terrain.water_depth[1][0], 1);
        assert_eq!(terrain.overlay_block[1][0], "water");
        assert_eq!(terrain.water_top[1][0], 65.0);
        assert_eq!(terrain.top_heights[1][0], 65.0);
        assert_eq!(waterflow.water_map, expected.water_map);
        assert_eq!(waterflow.rivers.len(), expected.rivers.len());
        assert_eq!(waterflow.waterfalls.len(), expected.waterfalls.len());
    }

    #[test]
    fn surface_biome_uses_top_y_not_first_section() {
        let chunk = ChunkRawData {
            chunk_x: 0,
            chunk_z: 0,
            blocks: vec![BlockEntry {
                local_x: 0,
                local_z: 0,
                y: 64,
                block_name: "stone".to_string(),
            }],
            biomes: vec![
                BiomeEntry {
                    local_x: 0,
                    y: -64,
                    local_z: 0,
                    biome_name: "minecraft:lush_caves".to_string(),
                },
                BiomeEntry {
                    local_x: 0,
                    y: 64,
                    local_z: 0,
                    biome_name: "minecraft:plains".to_string(),
                },
            ],
            data_version: 0,
            incomplete: false,
        };

        let terrain = extract_terrain(&chunk, &categories());
        assert_eq!(terrain.surface_biomes[0][0], "minecraft:plains");
    }
}
