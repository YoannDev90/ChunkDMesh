use serde::Deserialize;

/// Terrain shading configuration, mirroring Xaero's World Map defaults.
#[derive(Debug, Clone, Deserialize)]
#[serde(default)]
pub struct ShadingConfig {
    /// Brightness based on height above sea level (`terrain_depth`).
    pub terrain_depth: bool,
    /// 0 = none, 1 = height only, 2 = Xaero default directional slopes, 3 = smooth.
    pub terrain_slopes: u8,
    /// Average biome tints over the four cardinal neighbours.
    pub biome_blending: bool,
    /// `overworld`, `nether` or `end`; selects Xaero's shadow tint.
    pub dimension: String,
}

impl Default for ShadingConfig {
    fn default() -> Self {
        ShadingConfig {
            terrain_depth: true,
            terrain_slopes: 2,
            biome_blending: true,
            dimension: "overworld".to_string(),
        }
    }
}

impl ShadingConfig {
    /// Per-channel shadow multiplier used by Xaero's slope lighting.
    pub fn shadow(&self) -> (f32, f32, f32) {
        match self.dimension.as_str() {
            "nether" => (0.518, 0.678, 1.0),
            "end" => (1.0, 0.0, 0.0),
            _ => (1.0, 1.0, 1.0),
        }
    }
}

/// Xaero's height-based brightness: `height / 63`, clamped.
///
/// With the default slopes=2 the range is [0.9, 1.0]; lower slope settings use
/// the wider [0.7, 1.15] range.
pub fn depth_brightness(height: f32, slopes: u8) -> f32 {
    let (min, max) = if slopes >= 2 { (0.9, 1.0) } else { (0.7, 1.15) };
    (height / 63.0).clamp(min, max)
}

/// Xaero's directional slope lighting.
///
/// `vertical` is `height - north_height`, `diagonal` is
/// `height - north_west_height`. Returns a per-channel multiplier.
pub fn slope_brightness(
    vertical: i32,
    diagonal: i32,
    slopes: u8,
    shadow: (f32, f32, f32),
    glowing: bool,
) -> (f32, f32, f32) {
    if slopes == 0 {
        return (1.0, 1.0, 1.0);
    }
    if slopes == 1 {
        let factor = if vertical > 0 {
            1.15
        } else if vertical < 0 {
            0.85
        } else {
            1.0
        };
        return (factor, factor, factor);
    }

    let (ambient_colored, ambient_white, max_direct) = if glowing {
        (0.0, 1.0, 0.22222224)
    } else {
        (0.2, 0.5, 0.6666667)
    };

    let mut cos = 0.0f32;
    if slopes == 2 {
        let cross_z = -(vertical as f32);
        if cross_z < 1.0 {
            if vertical == 1 && diagonal == 1 {
                cos = 1.0;
            } else {
                let cross_x = (vertical - diagonal) as f32;
                let cast = 1.0 - cross_z;
                let magnitude = (cross_x * cross_x + 1.0 + cross_z * cross_z).sqrt();
                cos = cast / magnitude / 2.0f32.sqrt();
            }
        }
    } else if vertical >= 0 {
        if vertical == 1 {
            cos = 1.0;
        } else {
            let magnitude = ((vertical * vertical) as f32 + 1.0).sqrt();
            let cast = (vertical + 1) as f32;
            cos = cast / magnitude / 2.0f32.sqrt();
        }
    }

    let direct = if cos == 1.0 {
        max_direct
    } else if cos > 0.0 {
        (cos * 10.0).ceil() / 10.0 * max_direct * 0.88388
    } else {
        0.0
    };

    let white = ambient_white + direct;
    (
        shadow.0 * ambient_colored + white,
        shadow.1 * ambient_colored + white,
        shadow.2 * ambient_colored + white,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn close(a: f32, b: f32) -> bool {
        (a - b).abs() < 1e-4
    }

    #[test]
    fn depth_brightness_uses_xaero_clamps() {
        assert!(close(depth_brightness(0.0, 2), 0.9));
        assert!(close(depth_brightness(63.0, 2), 1.0));
        assert!(close(depth_brightness(100.0, 2), 1.0));
        assert!(close(depth_brightness(-64.0, 2), 0.9));
        assert!(close(depth_brightness(0.0, 1), 0.7));
        assert!(close(depth_brightness(100.0, 1), 1.15));
    }

    #[test]
    fn flat_ground_matches_xaero_direct_light() {
        // cos = 1/sqrt(2), rounded up to 0.8, then 0.8 * 2/3 * 0.88388.
        let brightness = slope_brightness(0, 0, 2, (1.0, 1.0, 1.0), false);
        let expected = 0.7 + 0.8 * (2.0 / 3.0) * 0.88388;
        assert!(close(brightness.0, expected));
        assert!(close(brightness.1, expected));
        assert!(close(brightness.2, expected));
    }

    #[test]
    fn south_facing_slope_gets_ambient_only() {
        let brightness = slope_brightness(-1, 0, 2, (1.0, 1.0, 1.0), false);
        assert!(close(brightness.0, 0.7));
    }

    #[test]
    fn nether_shadow_tints_channels() {
        let brightness = slope_brightness(0, 0, 2, (0.518, 0.678, 1.0), false);
        let white = 0.5 + 0.8 * (2.0 / 3.0) * 0.88388;
        assert!(close(brightness.0, 0.518 * 0.2 + white));
        assert!(close(brightness.1, 0.678 * 0.2 + white));
        assert!(close(brightness.2, 1.0 * 0.2 + white));
    }
}
