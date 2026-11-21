# Poly Haven integration — SoulAssetLib 1.0.0

## Use

1. Open the SoulAssetLib Asset Browser and select **Poly Haven** in the library sidebar.
2. Browse the actual Poly Haven website in the **Website** tab. Open an asset
   page; its available resolution and format choices load below the website.
3. Choose a resolution and format. Hover over the file-size summary to see the
   exact files selected. Texture sets use the preferred image format where
   available, falling back to available original formats for individual maps.
4. Select an existing enabled, writable registered library as the destination.
   Libraries are managed in the existing Libraries settings. No arbitrary folder
   browser or automatic library creation is used by Poly Haven downloads.
5. Click **Download to library**. The selected library refreshes after completion.
   Drag the downloaded asset card into Houdini normally.

The website's own download requests are disabled in the embedded browser: use
the addon button so files get registered and dependencies stay together.

If embedded browsing is unavailable, the **Catalog** tab provides API-backed
name/tag search and asset-type filters. You can also use **Open in browser** and
paste an asset page URL or ID into the address field, then click **Go / Select
asset**. Catalog loading is on demand; the addon does not contact Poly Haven on
ordinary SoulAssetLib startup. The catalog fallback currently lists asset names,
not thumbnail tiles; visual browsing is provided by the website.

## Supported assets

- HDRIs: available HDR/EXR resolutions.
- Textures: available resolutions of mapped PBR channels, including base color,
  roughness, OpenGL normal, displacement, metallic, AO and other supported maps.
  Material cards use the existing renderer/material builders.
- Models: available glTF/GLB, FBX, OBJ, Blender and USD files. Dependencies in the
  API's `include` field retain their relative paths. Native model material
  handling remains active for glTF/FBX/OBJ. Blender files use the addon's existing
  Blender-to-USD workflow, which requires a configured Blender installation.

Only choices actually returned by the API are shown. Resolution selection does
not resample source data. Blender/material wrapper files, backplates and unrelated
auxiliary images are not offered as texture/HDRI variants.

## Files, retries and refresh

Asset files are saved directly into the selected library. For example,
`LIB/studio_4k.exr`, with no HDRI/asset/resolution wrapper folders. Texture maps
and primary model files also live at the library root. Model dependencies retain
their internal relative layout when required to keep the original model valid.

Per-variant metadata and previews are in `.soulassetlib/polyhaven`. Keep this
metadata with the library so complete downloads retain their grouped cards.
Existing nested managed downloads remain readable. Multiple resolutions use
the original resolution-specific filenames; filename collisions are reported.

Downloads run off the UI thread, check available disk space and validate file
sizes and provided MD5 hashes. A hidden `.soulassetlib-downloads` directory stages
files on the destination volume; incomplete assets are not published to the
library. Cancellation can wait for the current network read (20-second timeout).
Retry reuses completed files whose server checksums match; partially transferred
individual files restart. A complete, unchanged variant is reused without
downloading again. Existing edited/corrupt variants are never overwritten:
move the old variant aside or choose another destination before retrying.

After an application crash, a leftover `download.lock` can prevent the same
variant from being retried. Once no download is running, remove that lock from
the corresponding staging directory. Preview failures do not discard otherwise
valid asset downloads; details are recorded in the manifest's `warnings` field.

Downloads only target libraries offered by the destination selector. Disabled,
read-only and unavailable libraries cannot receive downloads. Library variables
are applied by the central path resolver when importing the downloaded cards.

## Validation and limitations

See [TESTING.md](TESTING.md). Controlled transports cover publication,
cancellation, retries, collisions, rollback, card detection and shared library
roots. Real API/CDN transfers and in-Houdini browsing/rendering remain unverified.

Built against Poly Haven's documented API; requests identify SoulAssetLib and
the dialog includes a visible Poly Haven credit. This is not an official
Poly Haven product.

References:
- https://github.com/Poly-Haven/Public-API/blob/master/swagger.yml
- https://github.com/Poly-Haven/Public-API/blob/master/ToS.md
- https://polyhaven.com/all
