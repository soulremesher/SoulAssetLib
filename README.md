# SoulAssetLib 1.0.0

## Installation

Extract to a new folder. Keep your existing `user_libraries.json` and machine
settings, then run `install_soulassetlib.py` from Houdini's Python Shell and restart
Houdini. The installer replaces the SoulAssetLib package registration with a
literal installation path; it backs up the previous registration.

The package no longer creates installation, cache, vendor, or shared asset-root
environment variables. Add library paths first, then set each library's optional
Houdini Variable in its existing settings. Only those explicitly configured
library variables are exported. Cache settings remain ordinary preferences.
Old built-in base-root paths remain resolvable from machine settings without
exporting the obsolete variables. Existing HIP files that directly use an old
addon-created variable need a user-configured equivalent binding before use;
the addon does not silently rewrite scene parameters.

## Updating a library card

Drag the edited nodes from Houdini's network editor onto the existing card and
confirm **Update**. Shader networks, generic node presets, and saved HDA-node
snapshots update at the card's existing JSON filename, regardless of the dragged
nodes' names. The card retains its asset identity, increments its revision, and
backs up the exact previous file. Empty-space drops keep the existing new-save
workflow. Read-only destinations, incompatible network categories and cancelled
updates do not write an asset.

For a native `.hda`/`.otl` card, drag one instance of the same fully qualified
operator type/version onto it. The addon stages the update and checks the result
before replacing the existing file, preserving other definitions in that file.
Unlocked nodes supply their edited contents; locked nodes supply their current
definition. The node is not relocked/unlocked by the update. Houdini's normal HDA
save options govern the definition contents and initial parameters. A separate
source definition file is not overwritten. The prior target is backed up.
Houdini may refresh locked scene instances when an HDA definition changes;
ordinary saved network snapshots do not replace existing scene nodes.

## HDA discovery in registered libraries

Houdini receives library HDA definitions automatically at startup and after
library scans/refreshes. A machine-local index of library-relative HDA paths
supports recursive layouts and roots that differ between computers. Startup
discovery has a bounded disk-walk budget; the normal library scan registers any
additional files and fills the index for subsequent launches. Files encountered
within that budget are also discovered without opening the browser.

Disabled libraries, ignored/skipped folders and cloud-only placeholders are not
automatically installed. Registration uses Houdini's asset-install API without
creating global search-path variables or changing OPlibraries preferences.
Explicitly loading an HDA card selects that file's matching definition, so an
older same-named definition in a different library cannot silently win.

## Saving and importing

Use the existing Save Asset action or drag nodes into a writable library. Node
presets, wrangle setups, material networks and network recipes use Houdini's
native snapshot payload. This preserves string values, unexpanded variables,
expressions, animation, hidden parameters, spare templates, multiparms and ramp
keys, colors and interpolation. HDA fallbacks accompany node snapshots. Legacy
JSON node assets still load; older explicitly packaged material dependencies
retain their original import support.

Ramp-bearing nodes now save their complete native setup rather than reducing
the ramp to evenly spaced, quantized ASE color swatches. Existing ASE palettes
remain supported. Plain constant-color palette saving remains available through
its existing workflow.

Files such as bgeo/bgeo.sc and USD remain external source files; saving a node
that references them captures its original parameter text and does not bake,
collect or rewrite those files. Import path preferences apply to newly created
file references, not to parameters restored from a saved node snapshot.

Existing `.hda`, `.hdalc`, `.hdanc`, `.otl`, `.otllc`, and `.otlnc` libraries now
appear as node-asset cards. Loading a compatible operator library registers it
and creates its original operator type. Loading a Houdini Data recipe library
installs its recipes for Houdini's existing Recipes menus. To save an official
Houdini recipe directly, choose the asset library as its Custom File Path in
Houdini's native recipe save dialog. Saved SoulAssetLib node presets recreate
the saved nodes; native Houdini Recipes apply parameter presets to existing nodes.

## Poly Haven

Select Poly Haven in the sidebar and choose an existing writable library.
HDRIs download directly as `LIB/asset.exr` or `LIB/asset.hdr`; texture maps and
primary model files also land directly in that library. There are no addon-added
type, asset-name, or resolution folders. Model-relative dependency paths remain
intact where required by the source format. Metadata and previews are kept in
`.soulassetlib/polyhaven`, with temporary downloads in `.soulassetlib-downloads`.
Several downloaded assets can share one library without hiding unrelated files.
Existing files are never silently overwritten. Older nested downloads still scan.
See [docs/POLYHAVEN.md](docs/POLYHAVEN.md).

## SBSAR Material Editor & Live OpenPBR Preview

Opening an `.sbsar` asset's editor launches the dedicated floating
`SbsarEditorDialog` window maximized, exposing Substance parameters alongside a
live **1K (`1024px`)** interactive preview (switchable between `256`, `512`,
and `1024` pixels) and manual PBR texture baking with optional version/variant
naming. Available exportable SBSAR maps are auto-detected and preselected in the
Bake controls while unavailable channels are disabled.

- **OpenPBR 1.0 Hardware GLSL Viewport**: GLSL 3.30 Core shader (with automatic
  GLSL 1.20 and NumPy CPU fallbacks) featuring Energy-Preserving Oren-Nayar
  (EON) diffuse, Conductor F82-Tint Fresnel, Height-Correlated Smith-GGX,
  multi-scattering energy compensation, Kaplanyan-Hill geometric specular AA,
  exact IEC 61966-2-1 sRGB EOTF, **AgX Lookdev tone mapping**, 3-point direct
  lighting (Key/Fill/3D Rim), 5-tap hemisphere diffuse irradiance, Frostbite
  dominant-direction multi-tap specular IBL, Steep Parallax Occlusion Mapping +
  height self-shadowing on `Plane`, real vertex height displacement on 3D
  surfaces, trilinear mipmaps with `8x` anisotropic filtering, and a `4x` MSAA
  requested surface format.
- **Predefined Studio HDRIs & Preview Surfaces**: Switch live between 6
  built-in HDRI environments (`Studio Softbox`, `Studio Tomoco`, `Warm Sunset`,
  `Overcast Sky`, `Showroom`, `Dark Rim`) with Exposure (`EV`) and Displacement
  controls, and 6 high-tessellation surfaces (`Plane`, `Rounded Cube`, `Cube`,
  `Sphere`, `Rounded Cylinder`, `Cylinder`), plus individual 2D channel tabs.
- **Viewport Controls**:
  - `Plane`: Left-drag for infinite uncapped HDRI rotation, Middle-drag (MMB)
    to pan seamlessly across repeating tile boundaries at any zoom, scroll wheel
    to zoom, and double-click to reset.
  - 3D Surfaces: Left-drag to orbit, Right-drag or `Shift+Left-drag` for
    infinite uncapped HDRI rotation, Middle-drag (MMB) to pan the camera target,
    scroll wheel to dolly, and double-click to reset.

## Performance

- Normal panel opening no longer reloads the modules it just imported. Explicit
  development reload keeps its previous behavior.
- Machine configuration is parsed once per file signature, with invalidation
  after saving and detection of external changes. Callers receive independent data.
- Poly Haven detection no longer imports the HTTP/TLS stack during library scans.
- Numbered-file override normalization is reused across directory lookups.
- Native snapshots avoid Python-level parameter traversal and use compact JSON.
- Retry validation reuses its checksum results instead of hashing staged files twice.
- High-tessellation procedural 3D preview meshes (`sbsar_meshes.py`) use
  vectorized NumPy generation with `@lru_cache` and lazy per-shape OpenGL
  VBO/EBO upload, paired with coalesced SBSAR preview cooking.
- Shared theme QSS stylesheets, grid/tree filtering, and thumbnail/SQLite cache
  paths avoid redundant disk I/O and style regeneration during UI updates.

## Validation

See [docs/TESTING.md](docs/TESTING.md). Core addon modules and live OpenGL
SBSAR shader/mesh paths are verified via Houdini's `hython.exe -B` test runner
with isolated preferences; `tests/verify_in_houdini.py` and
`tests/verify_updates_in_houdini.py` remain available for interactive scene
roundtrip checks inside a running Houdini session.

No new addon buttons, shortcuts, or menu entries were added.

## Earlier SoulAssetLib release notes

The notes below document earlier releases; the behavior described above takes
precedence for material saving, library paths, and the Poly Haven interface.

## Added in this build

### Missing thumbnails and image codecs (0.6.3)

Preferences **Generate / Cache All Thumbnails** now creates missing HDRI and
texture previews before scaling them for the grid. Previously that button only
scaled existing previews and left cards without an image untouched. Existing
previews are preserved. Missing model/material previews are handed to the existing
generation pipeline and configured renderer; the image-cache summary lists those
separately as needing rendering, not as successfully cached.

The image pass reports actual cached/failed/skipped counts with failure details
in the status tooltip and Diagnostics. Missing or online-only source images are
skipped without mass downloads. Blender models without an existing preview need
conversion to USD before a geometry preview can be rendered. Required renderer
plugins/licenses still apply to model/material generation.

An optional in-process OpenImageIO path generates image previews without launching
`hoiiotool`; the executable remains a fallback when the Python library is unavailable.
For Qt installations without JPEG codecs, decoded PNG tiles provide a compatible
cache instead. Existing JPEG sources can be decoded through OpenImageIO. Clear Cache
handles both JPEG and PNG tiles. Full-resolution source assets are unchanged.

Validation: **89 automated tests**, Qt bulk-cache checks for generation, failure
reporting, renderer queueing and cancellation, and a real 4K studio EXR from the
local HDRIS library generated/cached/display-decoded through the production settings
button handlers. Full live Houdini model/material rendering still needs validation.

### Performance update (0.6.2)

- Reuse Blender classification and parsed JSON metadata within each scan. The
  memo is discarded on completion/cancellation; later scans always read fresh data.
- Vendor detection uses the walker's existing directory listing instead of
  probing every unrelated texture filename. Missing-layout checks avoid repeated
  filesystem calls while preserving the existing vendor readers.
- Preview discovery uses known directory contents to avoid probing absent files.
- Unchanged identity records no longer rewrite SQLite rows on every rescan.
- Live-watch plans deduplicate paths before installation, without synchronous
  filesystem existence checks. Watches/snapshots install in event-loop batches
  instead of delaying the first browser presentation. Local edit/refresh fallback
  scans use the worker, including flat libraries that need a full rescan.
- Ordinary imports skip loading the Blender conversion UI. Imports with no
  converted Blender sources skip traversing the library to refresh converted cards.
- HDRI node creation runs under the existing temporary Manual update wrapper,
  restoring the user's prior update mode even when import fails. This avoids
  intermediate recooks during dome setup; final rendering settings are unchanged.

Measured against 0.6.1 on the same local Poly Haven library, three full scans per
build: median **8.68 s -> 5.72 s** (34% less time). Both builds returned identical
manifests for **4,139 entries**, including metadata and preview paths, excluding
random UUIDs. These are filesystem scan timings with normal OS caching, not a
measurement of complete Houdini startup or renderer/image decoding performance.
Large HDRIs still require Houdini to load their full-resolution image data.

Validation: **85 automated tests**, the real Qt local-edit watcher smoke check,
and a 6,000-entry watch-plan check confirming no filesystem probes during planning
and batched installation of all paths. Live Houdini import/cook timings remain to
be checked in a licensed session. No asset formats or quality settings were removed.

### HDRI import hotfix (0.6.1)

EXR files in explicitly named HDRI directories (such as `HDRIS`, `HDRI` and
`Environment Maps`) now classify as environment assets even without `hdri` in
their filenames. HDRMaps filenames are recognized as well. Cached texture cards
with those paths are routed through the HDRI handler on import. Dropping onto a
Solaris network creates/wires a dome without requiring a selected node; selecting
a supported light still updates that light. Shader-network drops retain texture-node
behavior. Ordinary EXR render passes outside designated folders remain textures.
The detection version was increased to rebuild old scan/session classifications.
Validation: 79 automated tests, including six HDRI classification/routing regressions
with mocked Houdini node creation. Live Houdini gestures still need user validation.

### Named material parameter presets (0.6.0)

Select one shader node (or the exposed controls on your uber shader) in Houdini,
select a library folder in the browser, then click **Material presets...**.
Capture the current values, check the fields to include, enter a look name and
choose **Save checked as new preset**. A preset can contain a complete look or a
small override such as color and roughness. Reopen that folder's preset dialog,
choose a saved look and **Apply checked values** to the existing selected node.
Nodes and wiring are preserved; applying is one Houdini Undo step.

For Solaris, populate an **Edit Material Properties** node's editing interface
first, then capture/apply its parameter values the same way. Missing spare
parameters are reported, not created automatically. **Match parameter names across
different node types** permits compatible same-name fields, after reviewing the
checklist. This does not translate renderer parameters or USD input names.
Material/primitive selector fields with common names are unchecked by default;
review other target-specific fields before saving or applying.

Presets are data-only JSON under the selected folder's `.soulassetlib-presets/`.
They support numeric/color components, strings, toggles, menus and ramps. Numeric
expressions are captured at the current frame. Animated/driven or locked target
parameters are skipped with reasons. Multiparm layouts must already match;
buttons, layout controls and callbacks are not replayed. Texture paths remain
references. Select the actual shader if its controls are not exposed on a builder.
Read-only libraries permit applying existing presets, but reject new saves.

### Asset identity, portability and revision history (0.6.0)

The first rescan assigns persistent UUIDs and migrates legacy tag/collection keys.
`asset_ids.sqlite3` beside the addon records source locations and legacy aliases.
Same-filesystem moves/renames can recover IDs from file identity when the old
source is gone. Ambiguous matches, arbitrary cross-drive moves and externally
regrouped material sets cannot always be recovered. Copies remain distinct.
Native material snapshots also embed their UUID. Back up the ID registry together
with `asset_tags.sqlite3`, `project_collections.json` and your library configuration.

**Save selected material network... > Save portable** collects standard file
parameter dependencies into sibling `.soulassetlib-materials/` generations and
remaps the imported network to those files. Nested USD, supported OBJ/MTL/glTF
dependencies and tokenized sequences use the existing collector. Keep that hidden
folder with the JSON asset when moving it. Source node paths are unchanged.
Copying currently runs during the save and can take time for large packages.
Opaque plugin dependencies are not inferred; required renderer plugins and custom
node definitions still need to be installed. Updates preserve the asset's existing
portable/reference policy. Old dependency generations remain for revisions.

Select a saved network card and choose **Revision history...** to inspect backups
and restore one as a new revision, preserving the current network as another backup.
Scene copies stay unchanged. This is a metadata list; per-revision preview comparison
is not included. Existing stem-based backup folders remain readable.

Material updates/restores request a refreshed preview when automatic thumbnails
are enabled. Native previews require a single material builder compatible with the
preview renderer/context; unsupported selections keep the old image. A valid
renderer setup and license are required. Preview imports never fall back into the
real scene's material/stage network.

### Local live indexing (0.6.0)

**Live index** watches local indexed source files, asset folders and their ancestors,
debounces edits and scans affected top-level asset subtrees on a worker when safe.
Unchanged entries are retained. Root-level grouping, deleted subtrees and complex
layouts fall back to the existing full-library scan. This reduces reclassification;
cache validation can still inspect the wider tree. Remote libraries and paths that
the OS cannot watch retain manual refresh. Empty/unindexed directory trees may
need an initial manual refresh.

Validation: 73 automated tests plus real Qt preset save/apply and filesystem-watcher
smoke checks. Houdini scene operations use mocked HOM in tests. Native serialization,
renderer previews and interactive shader/LOP behavior still need testing in licensed
Houdini. Blender export also still needs a live application test on this machine.

Upgrade: close Houdini, back up the installed addon, then merge this release's files
into that same addon folder while preserving your configuration, databases, favorites
and caches. Restart Houdini and rescan. New installations can use
`install_soulassetlib.py` as described below.

### Custom tagging and indexed filters (0.5.0)

Select asset cards and choose **Tags... > Add tags to selected**. Enter comma-separated
tags; Unicode spelling, whitespace and case are normalized to avoid duplicates.
Bulk remove, rename/merge and global deletion apply to custom tags only. Imported
metadata remains intact. **Inspect selected tags / suggestions** shows shared tags,
custom assignments and conservative suggestions extracted from selected asset names.
Suggestions are never silently applied.

The new tag field filters exact tags: `wood, furniture, -damaged`. Choose ALL to require
every included tag or ANY to accept any included tag. Exclusions always apply. The
tag dropdown lists available tags with indexed asset counts. Tags combine with the
existing name search, `tag:` search, asset-type filters and project collections. Search
scope follows the browser's existing library/all-libraries controls. Clear all filters
also clears the tag field.

Local Poly Haven tags/categories are imported during library scans. Type, format and
available renderer metadata supply deterministic facets such as `type:model` and
`format:blend`. Custom assignments are stored in transactional `asset_tags.sqlite3`
beside the addon, indexed by the persistent asset identity used by project collections.
Tag lookups use an in-memory inverted index; typing does not rescan files or query
the database per asset. Reindexing happens on library presentation and tag edits.
Use **Refresh tags from other panels** after editing in another browser panel.

**Views... > Save search + tags as dynamic view** stores the current search text,
tag clauses and ALL/ANY mode. Recalling a view evaluates current indexed assets;
it respects the current folder/library/collection scope and other type filters.
Those other filters are not stored in the view. Tag renames also update saved rules.
**Create project collection from matching indexed assets** snapshots tag/search/type
matches across all active libraries into a normal collection. This snapshot is static;
saved searches are dynamic.

Back up `asset_tags.sqlite3` along with `project_collections.json` and your library
configuration and `asset_ids.sqlite3` when upgrading. The 0.6.0 identity registry
adds conservative rename/move recovery after the initial migration/rescan.
Offline assignments are retained.

### Updating saved shader networks (0.5.0)

Drag edited Houdini material builders/shader nodes directly onto an existing saved
network card. Confirm **Update** to replace that network at its existing path.
Alternatively select the card and edited Houdini nodes, then click **Update selected
material asset...**. Dropping on empty grid space still creates a new asset.

Updates preserve the asset name, custom tags, favorites and collection memberships.
An exact previous-file backup is written under `.soulassetlib-revisions/<asset>/` with
a unique timestamped filename. Native snapshots carry a revision counter. Failed
serialization leaves the asset unchanged; concurrent external modifications abort
the update instead of overwriting them. Read-only libraries reject updates.
Existing scene copies are not automatically modified. Version 0.6.0 requests preview
refresh after updates when automatic thumbnails are enabled. Legacy JSON networks can be updated into the
native material snapshot format. Non-material network updates are not included yet.

Validation: 56 unit tests, Qt tag-filter/saved-view smoke checks and a real Qt card-drop
handler check with mocked Houdini nodes. Actual native Houdini serialization and
interactive drag gestures still require validation in licensed Houdini.

- Blender model discovery and on-demand USD conversion before browser import.
- Poly Haven model classification excludes its material and HDRI `.blend` wrappers.
- Batch conversion with background scanning, progress, cancellation and per-file errors.
- Dependency-aware conversion cache and immutable generations for existing scenes.

## Blender models in the library (0.4.2)

Blender models appear directly in the browser as `Name (.blend)` cards alongside
their material cards. Import or drag a model as usual. The first import asks for
your Blender executable; click Convert to finish setup. Subsequent
uncached imports convert automatically and continue into Houdini. Cached imports
load directly. There is no separate converter menu required.

Conversion now writes `AssetName.usd` directly beside `AssetName.blend`. The USD
references geometry and textures in a hidden `.soulassetlib/AssetName/` folder
beside both files; keep that folder when moving the asset. The library refreshes
after import and shows separate `.blend`, `.usd` and material cards in that location.
An existing unrelated USD is preserved by choosing `AssetName_soul.usd` instead.
Rebuilding updates the generated sibling USD to its latest generation; scenes
referencing that sibling file pick up the new version when reloaded. Older geometry
generations remain on disk. Manually edited generated USDs are protected from
overwrite. Source folders must be writable; no invisible fallback location is used.

This update invalidates the pre-Blender library index and session snapshots so
old material-only listings are rescanned after restarting Houdini. Existing assets
and original library files stay unchanged. Use the All or Models filter to see
model cards; the Materials filter intentionally only shows materials.

Refresh your asset libraries after upgrading. `.blend` models now appear in the
normal grid. Importing or dragging them into Houdini opens the converter when
needed, then uses the resulting USD. Already-valid cached files load directly.
The converted cache includes standard USD Preview Surface materials and exported
textures. Original Blender files are never saved or modified. Source/texture changes,
changed Blender executables, converter updates and damaged outputs invalidate caches.

Blender must support USD export. Procedural shaders are not baked, and Geometry
Nodes/modifiers rely on Blender's evaluated export; arbitrary Blender graphs do not
become editable Houdini graphs. This version exports the current scene frame, not
animation. Multi-asset Blender scenes currently export together. Native Houdini
gallery publication of `.blend` source cards is excluded; use browser import.
Keep cache folders referenced by your scenes: they are not disposable thumbnails.

Validation: 521 models detected in the real local Poly Haven library; chair and
HDRI scan classifications checked; conversion queue/cache tests and offscreen UI
checks passed. Live Blender export could not be tested here because Windows denied
Blender startup (0xC0000022); live Houdini import also remains unverified. Treat this
as a development build and test one asset before batch-converting your library.

- Version 0.3.0 removes the 1,000-asset cap across browsing, saves, imports and
  gallery access, plus the bundled tools' edition gate and purchase prompts.
- Legacy force-cap environment settings are ignored. Refreshing libraries clears
  stale edition-lock flags. No numeric replacement ceiling is imposed.
- Saves no longer recount the entire library for quota checks. Writable-folder
  checks and concurrent-save reservations remain active, including overwrites.
- Technical protections such as file-parser bounds, offline-file handling,
  cancellation and dependency validation remain in place.

- Native editable material-network saves: drag material nodes into a writable
  library folder/grid.
- One selection becomes one asset, preserving internal shared connections.
- Native Houdini node payload stored with a checksum in a single JSON asset;
  no conversion to an HDA. Failed imports remove their partially created nodes.

- Project collections spanning multiple indexed libraries without moving or copying assets.
- Create empty collections or create one from the selected assets.
- Add selected assets, remove membership, rename and delete collections.
- Search and existing filters continue to refine a selected collection.
- Indexed/saved member count; offline or unavailable members stay recorded.
- Atomic metadata saves, duplicate-name validation and concurrent-writer protection.
- Separate SoulAssetLib modules, package, menu, panel, gallery prefix and machine settings.

The original thumbnail grid, inspector, renderer controls and theme system remain.
Project collections appear as a compact toolbar above the original browser controls.

## Install

1. Extract/place this entire folder in a stable, writable location.
2. In Houdini, open **Windows > Python Shell** and run the following, replacing the path:

```python
import runpy
runpy.run_path('C:/path/to/SoulAssetLib/install_soulassetlib.py', run_name='__main__')
```

3. Restart Houdini. Open **SoulAssetLib > Asset Browser**.
4. Add your existing asset folders in Libraries. Library contents are not copied.

The installer registers this folder for the current Houdini version. Re-run it for other versions as needed.

## Use project collections

Select cards in the browser, then **Manage > New from selected assets**.
Use **Add selected** to add cards to any existing collection. Choose a collection
in the dropdown to see its members across indexed libraries. Choose
**All — normal browsing** to return to the usual folder view.

Removing membership or deleting a collection does not delete any assets.
Collections are stored in `project_collections.json` beside this README.
Multiple panels can refresh their list using **Manage > Refresh collections**.

## Current limitations

- Membership uses library name, relative folder, asset name and type. Changing
  the physical library root keeps membership when the relative layout is the same.
  Renaming libraries/assets or moving assets internally requires re-adding them.
- Only indexed assets can appear; disabled/offline libraries retain saved membership.
- Maps mode can expose different entries from grouped-material mode; save and
  browse the relevant asset representation consistently in this first version.
- If a crash leaves `project_collections.lock`, close every Houdini instance
  before removing that lock. The JSON remains intact.
- Houdini import/render behavior and visual layout still require an in-app smoke test.

## Next milestones

1. Visual HDA presets with version metadata and thumbnail capture.
2. COP assets connecting generators, named outputs, bake settings and materials.
3. Publishing validation and explicit reports for dependencies outside a selection.
4. Published asset versions, scene usage tracking and deliberate updates.

Tests: `python -m unittest discover -s tests -v` (Houdini is not required).


## Original dependency tools (0.2.0)

### Saving material networks

1. Select a writable destination folder in the browser's library tree.
2. Drag material builders, a Material Library LOP, or a selection of shader nodes
   from Houdini's Network Editor onto that folder or the asset grid. Alternatively
   click **Save selected material network...** above the browser controls.
3. Name the asset. Multiple sibling nodes are saved together, keeping shared wires.
4. Load the resulting node asset through the browser into a compatible network.
   Loose shader selections require the same parent network type as their source.
   Full builders saved from `/mat`, `/shop` or `/stage` can fall back to that context.

Nodes remain editable; existing locked HDA nodes retain their existing definitions
and lock state. Required renderer plugins/custom node definitions must be installed.
Texture paths, expressions and external scene references retain their original
values; this feature does not embed textures or reconnect unselected external nodes.
Include all required sibling nodes, or save their containing material builder.
Use Collect Files separately when preparing a portable scene. Native snapshots
are Houdini-version-dependent, just like native scene data. New saves use native
snapshots; previous JSON node-tree assets remain supported.

Material snapshot serialization and rollback are verified with a mocked HOM
adapter; native save/load round trips still need testing in licensed Houdini.

### File formats

The browser already recognizes FBX, OBJ, Alembic (.abc), glTF/GLB,
USD/USDA/USDC/USDZ, BGEO/BGEO.SC, VDB and Redshift proxies (.rs).
Actual import/render support depends on Houdini and installed renderer plugins.
The dependency collector accepts any local file extension exposed by Houdini's
file-reference API; it is not restricted to USD.

| Format | Dependency collection |
| --- | --- |
| FBX, ABC, GLB, BGEO, RS | Copies directly referenced files without changing their bytes |
| VDB / geometry sequences | Collects existing frames and preserves frame tokens |
| OBJ + MTL | Recursively collects material libraries and texture maps; rewrites copied references |
| glTF | Collects external buffers and images; retains embedded data URIs |
| USD/USDA/USDC | Recursively collects layers and asset paths; rewrites copied references |
| Images / UDIM textures | Collects directly referenced files and existing matching tiles |
| USDZ | Recognized by browser; dependency collection currently reports it as unsupported |

Embedded dependencies inside opaque binaries such as FBX/GLB are not inspected.
External textures must be exposed as Houdini file references to be collected.
This is broad file support, not a guarantee of every format or vendor extension.
OBJ/MTL and glTF companion parsing currently expects UTF-8 text.

### Updating an existing installation

Close Houdini and back up your current SoulAssetLib folder. Extract the new
SoulAssetLib folder over the existing installation, replacing matching code files.
Keep your existing library/settings JSON files. Restart Houdini. If the installation
path stays the same, its package registration does not need to change.

Validation: automated filesystem, USD and adapter tests plus offscreen Qt dialog
construction. Full live Houdini import, HDA embedding and scene-copy validation
remain pending: this development environment could not acquire a Houdini license.

Open **SoulAssetLib > Relink Files** or **Collect Files**. These are original
tools. This build removes edition restrictions across the bundled browser and tools.

### Relink

Scan the scene, choose a search folder, optionally supply an old/new root mapping,
then review the checked replacements before applying. Only unique exact-name
matches and validated root mappings are proposed automatically. Ambiguous matches
remain unchecked: narrow the search folder or specify a root mapping.
Paths with $F, $F4, ${F4}, <UDIM>, printf frame tokens or hashes keep their tokens.
All matching existing files are included; missing frame/tile ranges are not inferred.
Changes are one Houdini undo group, with an old/new-path JSON history stored in
the Houdini preferences' `soulassetlib/relink-history` directory.

### Collect

Scan, choose a parent folder, review the destination, and collect into a new
timestamped folder. Existing folders are never overwritten. Includes unique
dependencies, collision-resistant paths, SHA-256 checksums and a JSON manifest.
File-backed USD references, payloads, sublayers and asset-valued texture paths
are traversed recursively; only copied layers are rewritten with relative paths.
Optional ZIP export. Cancellation leaves explicitly incomplete output.

Optional scene copy requires a saved scene and a separate hython process (and
an available Houdini license). The interactive scene is never changed by Collect.
The new scene references `$HIP/dependencies/...`; marked output parameters are
redirected into `$HIP/render`. Custom job variables and non-file string parameters
are not localized. A dependency bundle alone contains files and a remapping manifest,
not an automatically remapped scene. Copies of scenes should be smoke-tested before delivery.

### Boundaries of this version

- Missing dependencies, custom resolver paths, USDZ/package paths, parameter
  expressions/keyframes and unrecognized external non-parameter references
  block collection and appear in the scan for manual review.
- Relink edits direct Houdini file parameters. Missing references inside USD
  layers can be repaired into a new layer graph; originals remain unchanged.
  Missing OBJ/MTL/glTF sidecars are reported and block collection; repair those
  source references before collecting.
- External HDA libraries are collected. Optional scene-copy processing embeds
  their definitions in the copied scene. This requires validation in licensed Houdini.
- Output detection uses Houdini's `filechooser_mode` metadata. Review scan rows
  for custom nodes whose input/output metadata may be incomplete.
- Locked or changed parameters are rejected before relinking. Keep the scene
  unchanged while an operation runs. Run Scan again after editing or saving it.
- Long file copies and USD reads cancel between operations, not in the middle
  of a blocking filesystem call. Close is deferred until the worker finishes.

API references used for the original implementation:
https://www.sidefx.com/docs/houdini/hom/hou/fileReferences.html
https://www.sidefx.com/docs/houdini/hom/hou/hipFile.html
https://openusd.org/release/api/dependencies_8h.html
