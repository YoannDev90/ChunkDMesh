use crate::colors::BlockCategories;
use crate::nbt_parser::{BlockEntry, ChunkRawData};
use crate::waterflow::{find_water_from_maps, WaterflowData};
use std::collections::HashMap;

/// Extracted surface terrain for a 16×16 chunk column.
///
/// Includes height map, surface block IDs/names, cave flags, biomes, and height range.
#[derive(Debug, Clone)]
pub struct TerrainData {
    pub heights: [[f32; 16]; 16],
    pub surface_blocks: [[u16; 16]; 16],
    pub surface_block_names: [[String; 16]; 16],
    pub has_caves: [[bool; 16]; 16],
    pub surface_biomes: [[String; 16]; 16],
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
    let mut heights = [[0.0f32; 16]; 16];
    let mut surface_blocks = [[0u16; 16]; 16];
    let mut surface_block_names = empty_string_grid();
    let mut has_caves = [[false; 16]; 16];
    let mut surface_biomes = empty_string_grid();

    // Build biome lookup (first biome entry wins)
    let mut biome_grid = [[""; 16]; 16];
    for biome in &chunk.biomes {
        let x = biome.local_x as usize;
        let z = biome.local_z as usize;
        if biome_grid[x][z].is_empty() {
            biome_grid[x][z] = biome.biome_name.as_str();
        }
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

    for x in 0..16u8 {
        for z in 0..16u8 {
            let blocks = &columns[x as usize][z as usize];
            if !blocks.is_empty() {
                // Find surface (highest non-air, non-plant, non-water block).
                // Water is skipped so the block below (sand, gravel, stone) is the
                // surface, giving visible underwater topography with a blue overlay.
                for block in blocks.iter() {
                    let bx = x as usize;
                    let bz = z as usize;
                    if categories.water.contains(&block.block_name)
                        || categories.air.contains(&block.block_name)
                        || categories.plant.contains(&block.block_name)
                    {
                        continue;
                    }

                    let id = block_ids.get(block.block_name.as_str()).copied().unwrap_or(0);
                    surface_blocks[bx][bz] = id;
                    surface_block_names[bx][bz] = block.block_name.clone();
                    heights[bx][bz] = block.y as f32;

                    // Cave detection: check for >4 consecutive air blocks below surface
                    // Iterate bottom-up to correctly count consecutive air below surface
                    let mut air_count = 0i32;
                    for b in blocks.iter().rev() {
                        if b.y < block.y {
                            if categories.air.contains(&b.block_name) {
                                air_count += 1;
                                if air_count > 4 {
                                    has_caves[bx][bz] = true;
                                    break;
                                }
                            } else {
                                air_count = 0;
                            }
                        }
                    }
                    break;
                }

                // If no surface found (all water/air), try water
                if surface_blocks[x as usize][z as usize] == 0 {
                    for block in blocks.iter() {
                        if categories.water.contains(&block.block_name) {
                            let id = block_ids.get(block.block_name.as_str()).copied().unwrap_or(9);
                            surface_blocks[x as usize][z as usize] = id;
                            surface_block_names[x as usize][z as usize] = block.block_name.clone();
                            heights[x as usize][z as usize] = block.y as f32;
                            break;
                        }
                    }
                }
            }

            // Get biome for this column (empty = no tint)
            let biome = biome_grid[x as usize][z as usize];
            if !biome.is_empty() {
                surface_biomes[x as usize][z as usize] = biome.to_string();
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
        surface_blocks,
        surface_block_names,
        has_caves,
        surface_biomes,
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
        assert_eq!(waterflow.water_map, expected.water_map);
        assert_eq!(waterflow.rivers.len(), expected.rivers.len());
        assert_eq!(waterflow.waterfalls.len(), expected.waterfalls.len());
    }
}
