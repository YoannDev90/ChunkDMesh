use serde::Deserialize;
use crate::satellite::SatelliteConfig;
use crate::shading::ShadingConfig;

/// Selects the visual style used by the renderer.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Default)]
#[serde(rename_all = "lowercase")]
pub enum RenderStyle {
    /// Xaero-compatible flat shading (fidelity baseline).
    #[default]
    Xaero,
    /// Shaded-relief satellite look.
    Satellite,
}

/// Tiling configuration loaded from JSON.
///
/// Controls the render style, shading, biome tint and water overlay.
#[derive(Debug, Clone, Deserialize)]
#[serde(default)]
pub struct TilerConfig {
    pub style: RenderStyle,
    pub satellite: SatelliteConfig,
    pub shading: ShadingConfig,
    pub enable_shading: bool,
    pub enable_biome_tint: bool,
    pub enable_waterflow: bool,
}

impl Default for TilerConfig {
    fn default() -> Self {
        TilerConfig {
            style: RenderStyle::Xaero,
            satellite: SatelliteConfig::default(),
            shading: ShadingConfig::default(),
            enable_shading: true,
            enable_biome_tint: true,
            enable_waterflow: true,
        }
    }
}

impl TilerConfig {
    /// Load `TilerConfig` from JSON file path.
    ///
    /// # Errors
    ///
    /// Returns `Err` if file unreadable or JSON invalid.
    pub fn from_file(path: &str) -> Result<Self, String> {
        let content = std::fs::read_to_string(path)
            .map_err(|e| format!("cannot read config '{}': {}", path, e))?;
        serde_json::from_str(&content)
            .map_err(|e| format!("invalid config '{}': {}", path, e))
    }
}
