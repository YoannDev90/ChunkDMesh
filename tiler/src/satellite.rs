use serde::Deserialize;

use crate::colors::Rgb;

fn default_shallow() -> [u8; 3] {
    [70, 170, 210]
}

fn default_deep() -> [u8; 3] {
    [8, 32, 78]
}

/// Satellite-style rendering settings.
///
/// The Xaero style stays the fidelity baseline; this style deliberately
/// exaggerates relief and water depth to look more like a shaded relief map.
#[derive(Debug, Clone, Deserialize)]
#[serde(default)]
pub struct SatelliteConfig {
    /// Blend between flat lighting (0.0) and full hillshade (1.0).
    pub hillshade_strength: f32,
    /// Darkening of concave terrain (valleys, cliff bases).
    pub ambient_occlusion: f32,
    /// Colour water by depth instead of using the flat sprite overlay.
    pub water_depth: bool,
    pub water_shallow: [u8; 3],
    pub water_deep: [u8; 3],
    /// How much of the seabed shows through shallow water.
    pub water_clarity: f32,
    pub saturation: f32,
    pub contrast: f32,
    /// Darkening of the top and left edge of every block (0 = no grid).
    pub block_outline: f32,
    /// Number of 3×3 heightmap smoothing passes (0 keeps raw block heights).
    pub height_smoothing: u8,
    /// Subtle per-block brightness variation, as a fraction of 1.0.
    pub micro_detail: f32,
}

impl Default for SatelliteConfig {
    fn default() -> Self {
        SatelliteConfig {
            hillshade_strength: 0.60,
            ambient_occlusion: 0.30,
            water_depth: true,
            water_shallow: default_shallow(),
            water_deep: default_deep(),
            water_clarity: 0.35,
            saturation: 1.08,
            contrast: 1.03,
            block_outline: 0.0,
            height_smoothing: 0,
            micro_detail: 0.012,
        }
    }
}

/// Lambertian hillshade for a heightmap sampled on a 3×3 neighbourhood.
///
/// The light comes from the north-west at 45° altitude, which is the usual
/// cartographic convention. Missing neighbours keep the surface flat.
pub fn hillshade(
    _center: f32,
    west: Option<f32>,
    east: Option<f32>,
    north: Option<f32>,
    south: Option<f32>,
    strength: f32,
) -> f32 {
    let (Some(west), Some(east), Some(north), Some(south)) = (west, east, north, south) else {
        return 1.0;
    };
    if strength <= 0.0 {
        return 1.0;
    }

    // Two blocks separate opposite neighbours, so the vertical normal is 2.0.
    let dx = east - west;
    let dz = south - north;
    let nx = -dx;
    let ny = 2.0;
    let nz = -dz;
    let len = (nx * nx + ny * ny + nz * nz).sqrt();
    let (nx, ny, nz) = (nx / len, ny / len, nz / len);

    // Normalised light vector from the north-west at 45° altitude.
    let lx = -0.5;
    let ly = std::f32::consts::FRAC_1_SQRT_2;
    let lz = -0.5;
    let ll = (lx * lx + ly * ly + lz * lz).sqrt();
    let (lx, ly, lz) = (lx / ll, ly / ll, lz / ll);

    let lambert = (nx * lx + ny * ly + nz * lz).max(0.0);
    let flat = ly; // flat normal dot light = light's y component
    let shade = lambert / flat;
    (1.0 + strength * (shade - 1.0)).clamp(0.30, 1.55)
}

/// Darken columns surrounded by higher terrain.
pub fn ambient_occlusion(center: f32, neighbours: &[Option<f32>; 8], strength: f32) -> f32 {
    if strength <= 0.0 {
        return 1.0;
    }
    let mut occlusion = 0.0f32;
    let mut count = 0u32;
    for height in neighbours.iter().flatten() {
        occlusion += ((height - center).clamp(0.0, 4.0)) / 4.0;
        count += 1;
    }
    if count == 0 {
        return 1.0;
    }
    (1.0 - strength * (occlusion / count as f32)).clamp(0.55, 1.0)
}

/// Depth-coloured water blended with the visible seabed near the shore.
pub fn water_color(depth: f32, shallow: [u8; 3], deep: [u8; 3], clarity: f32, seabed: Rgb) -> Rgb {
    let t = (depth / 14.0).clamp(0.0, 1.0).sqrt();
    let shallow = Rgb::new(shallow[0], shallow[1], shallow[2]);
    let deep = Rgb::new(deep[0], deep[1], deep[2]);
    let water = shallow.blend(&deep, t);
    let seabed_visible = (clarity * (1.0 - t) * 0.5).clamp(0.0, 0.6);
    let mut result = water.blend(&seabed, seabed_visible);
    if depth <= 1.5 {
        result = result.blend(&Rgb::new(220, 240, 245), 0.16);
    }
    result
}

/// Saturation/contrast grade applied after shading.
pub fn grade(color: Rgb, saturation: f32, contrast: f32) -> Rgb {
    let r = color.r as f32;
    let g = color.g as f32;
    let b = color.b as f32;
    let gray = 0.299 * r + 0.587 * g + 0.114 * b;
    let adjust = |channel: f32| {
        let saturated = gray + (channel - gray) * saturation;
        ((saturated - 128.0) * contrast + 128.0).clamp(0.0, 255.0) as u8
    };
    Rgb::new(adjust(r), adjust(g), adjust(b))
}

/// Deterministic, cheap per-block brightness jitter.
pub fn micro_detail(global_x: i32, global_z: i32, amount: f32) -> f32 {
    if amount <= 0.0 {
        return 1.0;
    }
    let mut h =
        (global_x as u32).wrapping_mul(374_761_393) ^ (global_z as u32).wrapping_mul(668_265_263);
    h = (h ^ (h >> 13)).wrapping_mul(1_274_126_177);
    h ^= h >> 16;
    let value = (h & 0xFFFF) as f32 / 65_535.0;
    1.0 + (value - 0.5) * 2.0 * amount
}

#[cfg(test)]
mod tests {
    use super::*;

    fn close(a: f32, b: f32) -> bool {
        (a - b).abs() < 1e-4
    }

    #[test]
    fn flat_ground_has_no_hillshade() {
        assert!(close(
            hillshade(64.0, Some(64.0), Some(64.0), Some(64.0), Some(64.0), 0.8),
            1.0
        ));
    }

    #[test]
    fn north_west_slope_is_brighter_than_south_east_slope() {
        // Rising to the west and north means the surface faces the light.
        let lit = hillshade(64.0, Some(63.0), Some(65.0), Some(63.0), Some(65.0), 0.8);
        // Rising to the east and south means it faces away from the light.
        let shadowed = hillshade(64.0, Some(65.0), Some(63.0), Some(65.0), Some(63.0), 0.8);
        assert!(lit > 1.0, "lit slope should be brighter: {lit}");
        assert!(
            shadowed < 1.0,
            "shadowed slope should be darker: {shadowed}"
        );
    }

    #[test]
    fn valley_gets_ambient_occlusion() {
        let neighbours = [
            Some(66.0),
            Some(66.0),
            Some(66.0),
            Some(66.0),
            Some(66.0),
            Some(66.0),
            Some(66.0),
            Some(66.0),
        ];
        assert!(ambient_occlusion(64.0, &neighbours, 0.5) < 1.0);
        assert!(close(ambient_occlusion(64.0, &[None; 8], 0.5), 1.0));
    }

    #[test]
    fn deeper_water_is_darker_and_bluer() {
        let seabed = Rgb::new(200, 180, 140);
        let shallow = water_color(1.0, [70, 170, 210], [8, 32, 78], 0.3, seabed);
        let deep = water_color(14.0, [70, 170, 210], [8, 32, 78], 0.3, seabed);
        assert!(shallow.g > deep.g && shallow.b > deep.b);
    }

    #[test]
    fn micro_detail_is_stable_and_bounded() {
        let a = micro_detail(12, -34, 0.05);
        let b = micro_detail(12, -34, 0.05);
        assert_eq!(a, b);
        assert!((0.9..=1.1).contains(&a));
    }
}
