# ChunkDMesh

Distributed platform for Minecraft world pre-generation. Volunteer clients generate chunks in parallel, a central server orchestrates and assembles the result.

## Requirements

- Python 3.11+
- [uv](https://docs.astral.sh/uv/getting-started/installation/) (recommended) or pip

## Install

```sh
# With uv (recommended)
git clone https://github.com/YoannDev90/ChunkDMesh.git
cd ChunkDMesh
uv sync --extra dev

# With pip
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Usage

### Configure your world

Edit [`server/config/world_config.json5`](/server/config/world_config.json5):

```json5
{
  minecraft_version: "1.20.4",
  minecraft_loader: "fabric",
  loader_version: "0.16.14",
  chunky_version: "2.7.4",
  world_name: "MyWorld",
  dimension: "overworld",     // "overworld", "nether", "end"
  map_style: "satellite",     // "satellite" (shaded relief) or "xaero" (flat)
  center: [NaN, NaN],         // [x, z] — defaults to spawn
  seed: NaN,                  // defaults to random
  radius: 1024,               // render radius in chunks (16 blocks each)
  shape: "square",            // "square", "circle", "diamond"
  pattern: "regions",         // "regions", "loop"
  max_clients: NaN,           // no limit
  chunk_format: "sha256",     // upload encoding: sha256/raw, zlib, or zstd
  verification: false,        // double-generation integrity check
}
```

### Launch server (TUI)

```sh
uv run python run.py server
```

Server starts at `http://localhost:8000` with a live Rich TUI showing task stats, active clients, recent requests, and server metrics.

Set `CHUNKDMESH_INVITE_TOKEN` to require an invite from every client. Clients
can pass it with `--invite-token` or the same environment variable. Leave it
unset to keep anonymous registration.

### Launch client (TUI)

```sh
uv run python run.py client
```

Client connects to the server, benchmarks CPU, and generates chunks. The Rich TUI displays status, progress bar, per-step metrics, and system stats.

### Launch both (server + client)

```sh
uv run python run.py both
```

Starts server in background and client in foreground with a **unified TUI** that shows both server stats (tasks, requests, storage) and client progress (status, Chunky progress bar, per-step metrics) in a single screen.

### CLI options

| Flag | Description |
|------|-------------|
| `--host HOST` | Server bind address (default: `0.0.0.0`) |
| `--port PORT` | Server port (default: `8000`) |
| `--world-config PATH` | Path to world config JSON5 file |
| `--bg` / `--background` | Client background mode (no TUI, plain output) |
| `--auto-update` | Apply an available client update at startup |
| `--p2p` | Try the server torrent for `mods.zip` before HTTP (requires libtorrent) |
| `--benchmark` | Run and submit a generation benchmark before starting work |
| `--invite-token TOKEN` | Invite token when the server sets `CHUNKDMESH_INVITE_TOKEN` |

Examples:

```sh
# Custom port + config
uv run python run.py server --port 9000 --world-config my_world.json5

# Background client (logs to stdout)
uv run python run.py client --bg
```

### Direct module launch

You can also run server and client directly without `run.py`:

```sh
# Server directly
uv run python -m server.main

# Client directly
uv run python client/main.py --bg
```

## Web dashboard

| URL | Description |
|-----|-------------|
| `http://localhost:8000/admin` | Admin dashboard — heatmap, stats, progress |
| `http://localhost:8000/admin/map` | Interactive Rust-rendered map viewer |
| `http://localhost:8000/admin/stats` | JSON stats endpoint (storage + batches) |
| `http://localhost:8000/admin/heatmap` | JSON heatmap data |
| `http://localhost:8000/docs` | OpenAPI docs (Swagger UI) |

### Map viewer

The map viewer renders Minecraft regions to PNG tiles using a Rust bridge. Supports zoom levels 0–5, hover tooltips with block/biome data, and tiles are cached on disk.

Rendering follows Xaero's World Map surface algorithm: the largest up-facing
block model quad is sampled on an 8×8 grid, multiplied by the biome grass /
foliage / water tint (5-sample biome blending), then lit with Xaero's
height/depth and directional slope shading. Water and lava are composited as
translucent overlays using the vanilla sprite alpha.

The palette files live in `data/` (gitignored). They are generated on the first
palette request, or manually:

```sh
uv run python scripts/generate_block_palette.py                 # 1.20.4, auto-download
uv run python scripts/generate_block_palette.py --version 1.21
uv run python scripts/generate_block_palette.py --jar path/to/client.jar
```

To reproduce the look from an existing region file:

```sh
cargo build --release --manifest-path tiler/Cargo.toml
./tiler/target/release/mcmap \
  --palette data/block_colors.json \
  --biome-colors data/biome_colors.json \
  --biome-tints data/biome_tint_blocks.json \
  --block-categories tiler/config/block_categories.json \
  path/to/r.0.0.mca --all --output-dir /tmp/map
```

The optional `--config` JSON controls `enable_shading`, `enable_biome_tint`,
`enable_waterflow`, `style`, and `shading.{terrain_depth,terrain_slopes,biome_blending,dimension}`.
`terrain_slopes` is `0` (none), `1` (height only), `2` (Xaero default) or `3`
(smooth); `dimension` is `overworld`, `nether` or `end`. `--style xaero|satellite`
overrides the style from the command line. The satellite style accepts
`satellite.{hillshade_strength,ambient_occlusion,water_depth,water_shallow,
water_deep,water_clarity,saturation,contrast,block_outline,height_smoothing,micro_detail}`.
`block_outline` defaults to `0` (no grid); raise it to darken block edges.
`height_smoothing` defaults to `0` (raw block heights); raise it for a smoother relief.

For a larger synthetic demo (512×512 blocks, 21 biomes, 1024 PNG tiles and an
interactive viewer), run:

```sh
cargo run --release --manifest-path tiler/Cargo.toml --example world_demo -- demo_output/world
```

### Export

Admin reads, mutations, and exports require an operator token. Set it before
starting the server; the dashboard prompts for it on first load:

```sh
export CHUNKDMESH_ADMIN_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

```sh
# Assemble validated regions
curl -X POST http://localhost:8000/admin/assemble \
  -H "Authorization: Bearer $CHUNKDMESH_ADMIN_TOKEN"

# Export world via API
curl -X POST http://localhost:8000/admin/export \
  -H "Authorization: Bearer $CHUNKDMESH_ADMIN_TOKEN"

# Download exported archive
curl -O -H "Authorization: Bearer $CHUNKDMESH_ADMIN_TOKEN" \
  http://localhost:8000/admin/download/<filename>.tar.gz
```

If `CHUNKDMESH_ADMIN_TOKEN` is not set, admin routes return `503` instead of
running unauthenticated. Client JWTs are not accepted for admin actions.
`/health` and `/metrics` remain public for probes and Prometheus.

## Architecture

```mermaid
flowchart LR
    Admin[Admin] -->|config| Server
    Client[Client Worker] <-->|REST API| Server
    Server -->|.tar.gz| World[World Export]
    Client --> Java[Java + Loader + Mods]
    Java --> MC[Minecraft Server + Chunky]
    MC --> Client
```

## Flow

1. Admin configures world (seed, radius, shape, MC version, loader)
2. Server splits zone into region tasks (32x32 chunks each) in spiral order
3. Clients connect with power score benchmark, get JWT + batch of regions
4. Each client detects/downloads Java, installs loader + mods, launches headless MC server
5. Chunky generates chunks via RCON commands
6. Clients Zstd-compress `.mca` files and upload with SHA-256 hashes
7. Server validates hashes, optionally double-checks with redundant generation
8. Assembler copies validated regions to exports directory
9. Exporter creates `.tar.gz` archive ready for use

## Features

- **Multi-loader**: Fabric, Forge, Quilt, NeoForge
- **Heartbeat**: Clients send periodic heartbeats; dead clients auto-reassign their tasks
- **Verification**: Optional double-generation for integrity checking
- **S3/R2**: Cloud storage for ephemeral deployments (Render, Vercel)
- **P2P**: BitTorrent distribution for mods.zip
- **Heatmap**: Real-time interactive map of generation progress
- **Benchmark**: Client speed scoring for fair task distribution
- **Rust tiler**: Fast region-to-PNG rendering for map viewer
- **TUI**: Rich-based terminal UIs for both server and client

## Testing

```sh
uv run pytest -v
```

## Linting

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy server/ --ignore-missing-imports
```

## Licence

Apache v2.0 -- see [`LICENSE`](/LICENSE)
