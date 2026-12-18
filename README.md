# SoulAssetLib

**Studio-grade asset browser, hardware OpenPBR `.sbsar` material lookdev editor, and Solaris/USD pipeline toolkit for SideFX Houdini.**

> **Version:** `1.0.0` · **Runtime:** Houdini Python 3.11 / 3.13 · **UI:** PySide6 / PySide2 + OpenGL 3.30 Core (with GLSL 1.20 & NumPy CPU fallbacks)

---

## Table of Contents

- [Overview](#overview)
- [Key Features](#key-features)
- [SBSAR Material Editor & Live OpenPBR Viewport](#sbsar-material-editor--live-openpbr-viewport)
- [Installation & Setup](#installation--setup)
- [Supported Libraries & Formats](#supported-libraries--formats)
- [Houdini Menu & Pipeline Utilities](#houdini-menu--pipeline-utilities)
- [Project Structure](#project-structure)
- [Performance Architecture](#performance-architecture)
- [Testing & Verification](#testing--verification)
- [Additional Documentation](#additional-documentation)
- [License & Third-Party Notices](#license--third-party-notices)

---

## Overview

**SoulAssetLib** integrates directly into SideFX Houdini as a Python Panel (`SoulAssetBrowser`) and menu suite (`SoulAssetLib`, `File → Save Incremental [Soul]`). It unifies local user libraries, Poly Haven & Substance integration, live `.sbsar` parameter editing and PBR baking, native Houdini node/material network snapshots, HDA discovery, Blender-to-FBX conversion, and dependency relinking/collection into one workflow without polluting your environment with mandatory global root variables.

---

## Key Features

### Multi-Library Asset Browser
- **Local, Substance & Poly Haven Catalogs**: Browse local project/user folders, OBJ+MTL sets, Substance `.sbsar` archives, and Poly Haven assets in one unified grid.
- **Poly Haven Direct Downloads**: Download HDRIs (`.exr`/`.hdr`), texture maps, and models directly into any selected writable library root without extra addon-forced asset/resolution nesting (see [docs/POLYHAVEN.md](docs/POLYHAVEN.md)).
- **Persistent Asset Identity & Tagging**: SQLite-backed tag indexing (`asset_tags.sqlite3`), search/type/tag filters, and stable asset identity tracking across revisions.
- **Live Filesystem Watching**: Debounced directory watchers keep asset trees and flat views synchronized in place without blocking the UI thread.
- **Houdini-Adaptive UI Styling**: Follows SoulStory's `DESIGN.MD` v2.0 visual rules—a 4-tier surface ramp with subtle top-edge highlights, full-pill buttons/tabs/chips/nav rows, high-contrast inverted CTA pills (such as **Open in Browser** in Quick Search), generous rounded cards/popups, and WCAG AA contrast—while dynamically deriving every color and painter token from the active SideFX Houdini `QPalette` and Pluto highlight.

### Quick-Search Palette, Smart Tab Toggle & Custom Shortcuts
- **Quick-Search Assets (`Alt+S`)**: FX-Console-style popup at the cursor that searches across asset names, saved presets, tags, folders, and libraries (works immediately even when SoulAssetLib starts hidden behind another tab by reading cached scans without blocking on a directory fingerprint walk, and warms up a docked panel in the background).
  - Supports type and filter prefixes (`m:` material/PBR, `g:` model/plant, `h:` HDRI, `t:` texture/atlas, `n:` node tree, `a:` audio, `c:` OpenCL, `p:` presets, `f:` favorites).
  - Direct preset-name search surfaces matching preset rows underneath their asset and auto-selects the top matching preset.
  - Navigate with **`Up`/`Down`**, **`Tab`/`Shift+Tab`**, or **`PgUp`/`PgDown`**.
  - Press **`Enter`** (or click a result) to enter Houdini's interactive ready-to-place node cursor (`selectPosition`) and drop the asset directly where you click in the Network Editor (press **`Esc`** to cancel).
  - Press **`Ctrl+Enter`** (or click **Open in Browser**) to jump straight to the Asset Browser tab.
- **Main Panel Search Bar**: Supports multi-word token search (order-independent), the same type/preset/favorite prefixes (`m:`, `g:`, `h:`, `t:`, `n:`, `c:`, `p:`, `f:`), preset-name matching, and `#tag` / `tag:` filtering with a snappy 75 ms debounce.
- **Smart Tab Toggle (`Alt+A`)**: Flips between `SoulAssetLib` and whichever tab you had open previously in that pane (such as the Parameter Interface) without stealing keyboard focus—or opens/raises a floating window if the panel isn't docked.
- **Global Shortcut Settings**: Both shortcuts are registered globally across Houdini panes via `QApplication` event filtering and can be rebound (click to record, `Backspace`/`Delete` to clear, **Reset** to restore defaults) under **Preferences → Shortcuts**, with inline conflict warnings against SoulShot (`Alt+Q`/`Alt+W`/`Alt+E`).

### SOP Geo Import & Drag-and-Drop Path Replacement
- **SOP Geo Import Menu (Simple vs Full)**: Dropping a geometry asset into a SOP network opens a cursor popup menu letting you choose between **Simple Import** (only the single `file`, `usdimport`, `alembic`, or `gltf` node—no `unpackusd`, `xform`, `attribdelete`, `material`, or `OUT` null) and **Full Import** (the complete transform, attrib-delete, material, and `OUT` chain). Configure the default (`Ask on Drop (Menu)`, `Simple`, or `Full`) under **Preferences → Geometry Import → SOP Geo Import**.
- **In-Place File Path Replacement (`$VAR`)**: Dragging a geometry asset (`.fbx`, `.usd*`, `.obj`, `.bgeo*`, `.abc`, `.vdb`, `.gltf`/`.glb`, etc.) directly onto an existing `file`, `filecache`, `usdimport`, `alembic`, `gltf`, `fbxcharacterimport`, `reference`, `sublayer`, or matching `FileReference` node (or its Parameter Pane) replaces its file path in place with the `$VAR`-relativized path in a single undo group. Dropping an asset card onto a Houdini parameter `QLineEdit` also pastes its `$VAR`-relativized path.

### Native Snapshots, Presets & Card Updates
- **Exact Native Houdini Snapshots**: Save and restore shader networks, wrangle setups, node presets, ramps (preserving full keys, colors, and interpolation), multiparms, expressions, animation, hidden parameters, spare templates, and unexpanded variables.
- **Named Material Parameter Presets & Revisions**: Store and recall named material parameter variations and browse/restore previous asset revisions from the Inspector sidebar.
- **In-Place Card Updates**: Drag edited nodes from Houdini's network editor onto an existing card and confirm **Update** to increment its revision and back up the prior version—without losing asset identity or overwriting unrelated cards. Native `.hda`/`.otl` cards stage and validate updated operator definitions safely.
- **External Media Policy**: Geometry/USD references (`bgeo`/`bgeo.sc`, `.usd*`) retain their authored parameter paths rather than silently rewriting or duplicating source caches.

### COPs & MaterialX PBR Node Setup & Universal Auto-Shader Presets
- **COPs PBR Texture Configuration**: Dropped B&W/scalar data maps (roughness, metallic, displacement, AO, opacity, etc.) are configured as `mono` AOVs with `Y`-layer preservation on Y-only EXRs, while color, normal, and packed ARM maps use `RGB`.
- **MaterialX `mtlximage` PBR Setup**: Automatically sets `color3` for color maps, `float` + `Raw` for scalar data maps, and `vector3` + `Raw` for normal maps wired into `mtlxnormalmap` using Houdini's MikkT preset (`karma_mikkt=1`).
- **Universal Auto-Shader Presets (`presets/`)**: Ships ready-to-drop Karma/MaterialX auto-shader presets—`UniversalShaderKarmaHex`, `UniversalShaderKarmaHexTriplanar`, and `UniversalShaderMtlxImage`—for instant shader creation and texture auto-wiring.

### HDA Discovery & Houdini Recipes
- **Automatic Library HDA Registration**: Recursively indexes `.hda`, `.hdalc`, `.hdanc`, `.otl`, `.otllc`, and `.otlnc` files within enabled libraries using a bounded startup walk budget plus background scan completion.
- **Exact Definition Selection & Recipes**: Loading an HDA card selects that exact file's definition so stale same-named operators in other libraries do not shadow it. Houdini Data recipe libraries install into Houdini's native Recipes menus.

### Blender-to-FBX Conversion Pipeline
- Automatically discovers `.blend` assets and converts them on demand (or in background batches with cancellation and per-file error reporting) to self-contained sibling `.fbx` files with embedded textures for direct Houdini / Solaris import.

---

## SBSAR Material Editor & Live OpenPBR Viewport

Double-clicking or editing an `.sbsar` card opens the dedicated floating **`SbsarEditorDialog`** window **maximized**, presenting all exposed Substance parameters alongside a live interactive lookdev viewport and manual high-resolution PBR map baker.

### Lookdev Rendering & Shader Pipeline
- **OpenPBR 1.0 Surface Shading**:
  - **EON Diffuse BRDF**: Energy-Preserving Oren-Nayar (`openPBR_EON_Diffuse`) for accurate rough and grazing diffuse response.
  - **Conductor F82-Tint Fresnel**: Physical metallic edge tinting (`openPBR_ConductorF82`) paired with dielectric F0 = 0.04 (`IOR 1.5`).
  - **Height-Correlated Smith-GGX & Multi-Scattering**: `V_SmithGGXCorrelated` visibility with multi-bounce energy compensation (`envBRDFApprox`) and Kaplanyan-Hill geometric specular anti-aliasing (`dFdx`/`dFdy`).
  - **IEC 61966-2-1 Color Pipeline + AgX Tone Mapping**: Exact `sRGBToLinear` decode, **AgX Lookdev tone mapping** (`agxDefaultContrastApprox` + `agxTonemap`) for hue-preserving highlights, and sRGB OETF with screen-space dithering.
- **Studio Lighting, IBL & Surface Relief**:
  - **6 Built-In HDRI Environments**: `Studio Softbox`, `Studio Tomoco`, `Warm Sunset`, `Overcast Sky`, `Showroom`, and `Dark Rim` with live Exposure (`EV`) adjustment and blurred 3D studio backdrop.
  - **3-Point Direct + Multi-Tap IBL**: Calibrated Key, Fill, and 3D Rim lights paired with a 5-tap hemisphere diffuse irradiance probe (`evalIrradiance`) and Frostbite dominant-direction multi-tap specular IBL (`evalSpecularIBL`).
  - **Steep Parallax & Real Vertex Displacement**: 16-step Steep POM with 5 binary refinement steps and height self-shadowing on `Plane`; live vertex normal displacement on subdivided 3D meshes (`Disp` control).
  - **Hardware Filtering**: `1024px` (**1K**) default live preview (switchable `256` / `512` / `1024`), trilinear mipmaps (`LinearMipMapLinear`), up to `8x` anisotropic filtering, and a `4x` MSAA / 24-bit depth requested surface format.
- **6 High-Tessellation Surfaces & 2D Inspection**:
  - `Plane`, `Rounded Cube`, `Cube`, `Sphere`, `Rounded Cylinder`, and `Cylinder`, plus individual raw 2D map tabs (`Base Color`, `Normal`, `Roughness`, `Metalness`, `Height`, `AO`, `Emissive`, `Opacity`, `ARM`) and auto-detected DirectX/OpenGL normal Y-flip.
- **Smart Map Baking & Versioning**:
  - Auto-detects channels actually exported by the `.sbsar` and preselects/enables only available maps.
  - Bakes `1K`–`8K` textures directly into the material folder with optional `Version` variant tags grouped under the material's Inspector **Versions** list.

### Viewport Controls

| Surface Mode | Left-Drag (`LMB`) | Middle-Drag (`MMB`) | Right-Drag / `Shift+LMB` | Scroll Wheel | Double-Click |
| --- | --- | --- | --- | --- | --- |
| **Plane** (OpenPBR Combined) | Rotate HDRI light infinitely (uncapped) | Pan seamlessly across tiled repeats (at any zoom) | Pan when zoomed (`> 1.0x`) | Zoom (`1.0x`–`6.0x`) | Reset view, pan & HDRI |
| **3D Surfaces** (`Sphere`, `Rounded Cube`, etc.) | Orbit camera around surface | Pan camera target in view plane | Rotate HDRI light infinitely (uncapped) | Dolly camera (`1.5`–`4.8`) | Reset orbit, pan & HDRI |
| **2D Channel Tabs** | — | Pan when zoomed | Pan when zoomed | Zoom (`1.0x`–`6.0x`) | Reset zoom & pan |

---

## Installation & Setup

### Option 1: Automatic Registration (Recommended)
1. Extract or clone **SoulAssetLib** to a persistent folder on disk.
   *(If upgrading an existing setup, copy over your `user_libraries.json` rather than committing it.)*
2. Launch SideFX Houdini and open **Windows → Python Shell**.
3. Run [`install_soulassetlib.py`](install_soulassetlib.py):
   ```python
   exec(open(r"PATH/TO/SoulAssetLib/install_soulassetlib.py", encoding="utf-8").read())
   ```
   This backs up any prior registration as `SoulAssetLib.json.bak` and writes a literal package path to `$HOUDINI_USER_PREF_DIR/packages/SoulAssetLib.json`.
4. **Restart Houdini**, then open **SoulAssetLib → Asset Browser** from the top menu bar.

### Option 2: Manual Houdini Package Install
Copy [`SoulAssetLib.json`](SoulAssetLib.json) into `$HOUDINI_USER_PREF_DIR/packages/SoulAssetLib.json` and replace `EDIT_ME_TO_SOULASSETLIB_ROOT_ABSOLUTE_PATH` with the absolute path to your `SoulAssetLib` directory.

### Library Variables & Preferences
- SoulAssetLib does **not** inject global installation, cache, vendor, or shared root environment variables.
- Register your library folders first, then configure each library's optional **Houdini Variable** inside its library settings; only explicitly configured library variables are exported.

---

## Supported Libraries & Formats

| Category | Supported Formats & Integrations |
| --- | --- |
| **Libraries & Sources** | Local/User folders, Poly Haven, Substance (`.sbsar`), OBJ+MTL |
| **3D Geometry & Scenes** | `.usd`, `.usda`, `.usdc`, `.usdz`, `.bgeo`, `.bgeo.sc`, `.fbx`, `.obj`+`.mtl`, `.vdb`, `.blend` (via FBX conversion) |
| **Materials & Textures** | `.sbsar`, PBR texture sets, OpenPBR / Karma / MaterialX / Shader networks, `.exr`, `.hdr`, `.png`, `.jpg`, `.tif` |
| **Houdini Native** | `.hda`, `.hdalc`, `.hdanc`, `.otl`, `.otllc`, `.otlnc`, Houdini Recipes, JSON node/network snapshots, `.ase` palettes |

---

## Houdini Menu & Pipeline Utilities

Registered via [`MainMenuCommon.xml`](MainMenuCommon.xml), [`OPmenu.xml`](OPmenu.xml), [`PARMmenu.xml`](PARMmenu.xml), and [`scripts/456.py`](scripts/456.py):

- **SoulAssetLib → Quick Search Assets…**: Opens the FX-Console-style quick-search popup at the cursor (`Alt+S`).
- **SoulAssetLib → Toggle Asset Browser Tab**: Switches between `SoulAssetLib` and the previous tab in its pane (`Alt+A`).
- **SoulAssetLib → Asset Browser**: Opens the floating Asset Browser Python Panel (`SoulAssetBrowser`).
- **SoulAssetLib → Project Variables & File Link Manager...**: Manage per-library Houdini environment variables and inspect/remap file links (`soul_tools/project_vars_ui.py`).
- **SoulAssetLib → Relink Files / Collect Files**: Repath broken external dependencies or collect scene assets into portable project structures (`soul_pipeline/dialog.py`).
- **File → Save Incremental [Soul]**: Versioned `.hip` saving helper (`soul_tools/save_incremental.py`).
- **Included HDAs**: [`otls/SOUL_Karma_Preview.hda`](otls/SOUL_Karma_Preview.hda).

---

## Project Structure

```text
SoulAssetLib/
├── SoulAssetLib.json                # Houdini package manifest template
├── install_soulassetlib.py          # Interactive Houdini package installer
├── MainMenuCommon.xml               # Top menu bar entries (SoulAssetLib + File)
├── OPmenu.xml / PARMmenu.xml        # Node & parameter context menu hooks
├── AssetGallerySourceMenu.xml       # Solaris gallery integration
├── MaterialCatalogSourceMenu.xml    # Solaris material catalog integration
├── user_libraries.template.json     # Clean template for user library definitions
├── docs/                            # POLYHAVEN.md and TESTING.md
├── otls/                            # SOUL_Karma_Preview.hda
├── presets/                         # ShaderMix, edge-wear & universal auto-shader presets
├── python_panels/                   # SoulAssetBrowser.pypanel definition
├── scripts/                         # Houdini startup script (456.py)
├── tests/                           # Unit & Houdini integration test suites
├── python3.13libs/                  # Python 3.13 sys.path bootstrap (pythonrc.py)
└── python3.11libs/
    ├── soul_asset_browser/          # Browser UI, SBSAR editor, OpenPBR shader & readers
    ├── soul_dragdrop/               # Drag-and-drop import/update service
    ├── soul_pipeline/               # Material presets, Blender->FBX, relink/collect
    └── soul_tools/                  # Incremental save, project vars, scene/USD deps
```

---

## Performance Architecture

- **Zero-Churn Imports & Config Caching**: Normal panel launches skip redundant `importlib.reload` passes; machine settings parse once per file mtime/size signature.
- **Fast Search & Preset Indexing**: Uses a folder-level mtime-cached preset index (`preset_index.py`) invalidated automatically on save/rename/delete, type-bucketed `SearchIndex` lookups with lazy background pre-warming, non-fingerprinting fast cold scan cache loading (`load_scan_cache_fast`), and deduplicated async thumbnail decoding.
- **Lazy In-Process Thumbnail & Scan Caching**: Uses OpenImageIO in-process resizing (falling back to `hoiiotool` when needed), hands thumbnail cache checks off the GUI thread to `ThumbnailCacheWorker`, reuses walker directory listings during vendor detection, and avoids rewriting unchanged SQLite identity rows.
- **Vectorized Procedural Preview Meshes**: `sbsar_meshes.py` generates subdivided 3D meshes (`Cube` / `Rounded Cube` 49k tris, `Sphere` 22.5k tris, `Cylinder` / `Rounded Cylinder` 24k–32k tris) in ~12 ms total via NumPy, cached with `@lru_cache` and uploaded lazily per shape to OpenGL VBO/EBOs.
- **UI & Shader Responsiveness**: Caches shared theme QSS strings, batches incremental filesystem watcher updates cleanly, and coalesces live `.sbsar` cooking with rapid slider drags.

---

## Testing & Verification

Run targeted unit and OpenGL tests through Houdini's `hython.exe` with isolated test preferences so your active Houdini user config and tag database stay untouched:

```powershell
$env:PYTHONPATH="F:\Houdini\SoulAssetLib-dev\SoulAssetLib\python3.11libs"
$env:HOUDINI_USER_PREF_DIR="$env:TEMP\sal_test_prefs\houdini__HVER__"
$env:SOUL_ASSET_ID_DB="$env:TEMP\sal_test_prefs\ids.sqlite"
& "D:\Houdini 22.0.508\bin\hython.exe" -B -m unittest tests.test_substance_watcher tests.test_asset_delete_cache tests.test_performance_and_fixes tests.test_del_key_and_var_delete tests.test_thumbnail_pipeline_overhaul -v
```

See [docs/TESTING.md](docs/TESTING.md) for testing conventions and [`tests/verify_in_houdini.py`](tests/verify_in_houdini.py) / [`tests/verify_updates_in_houdini.py`](tests/verify_updates_in_houdini.py) for interactive Houdini session roundtrip verification.

---

## Additional Documentation

- [Poly Haven Integration](docs/POLYHAVEN.md)
- [Testing Guide](docs/TESTING.md)

---

## License & Third-Party Notices

See [LEGAL-NOTICE.md](LEGAL-NOTICE.md). The bundled `send2trash` module retains its original license under [`python3.11libs/soul_asset_browser/_vendor/send2trash/LICENSE`](python3.11libs/soul_asset_browser/_vendor/send2trash/LICENSE).
