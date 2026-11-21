# SoulAssetLib 1.0.0 validation

## Automated checks

155 tests discovered; **147 passed, 8 skipped**, using Python 3.13 from the
installed Houdini 22 runtime. Skips concern unavailable OpenUSD, OpenImageIO
and licensed Houdini integration dependencies. No tests were removed.

Updated expectations reflect intentional changes: literal package paths without
global variables, embedded native HDA fallbacks and flat Poly Haven destinations.
Legacy portable material-package imports remain covered and supported.

The suite additionally covers same-file shader/HDA-snapshot replacement,
unchanged card identity, exact backups, category/type mismatch rejection,
multi-definition HDA preservation, failed/colliding saves, HDA registry caching,
startup discovery, machine-root rebinding, disabled/ignored/skipped paths,
cloud-only placeholders and main-thread-only HOM installation.

`tests/verify_card_drops_qt.py` sends real Qt drag-enter/move/drop events to the
grid's **list viewport**, through the actual card handler and update backend,
with controlled HOM and files. It passed for shader-network and HDA replacement,
hovered-card targeting while another card is selected, exact-once updates,
identity preservation, definition registration and empty-space save routing.
This is an actual Qt event-path check; native Houdini APIs remain controlled.

The suite covers:

- Only explicit library bindings are exported; renamed/removed bindings retire;
  subsequent external environment changes are preserved.
- Newly added libraries store an absolute root without choosing a variable.
- Relative/absolute reference policies and machine-specific library bindings.
- Machine configuration parsing reuse, independent returned dictionaries,
  save invalidation and external changes.
- Scan startup without importing Poly Haven's HTTP/TLS implementation.
- Flat downloads of several assets alongside unrelated files, material/model
  routing, original model dependency links, repeat downloads, checksum failures,
  filename collisions, cancellation, failed publication rollback and retry reuse.
- Native snapshot save/load boundaries, failure rollback, concurrent save
  protection, legacy string/expression preservation and wrangle snapshot capture
  without evaluating or rewriting parameters.
- HDA-file detection without loading Houdini, compatible operator installation,
  and Data recipe registration without creating or mutating operator nodes.
- Existing Solaris HDRI target-only updates and unconnected creation behavior.

Offline Qt checks passed for the Poly Haven sidebar, registered-library selector,
asset selection, resolution changes, asynchronous completion, failure recovery,
reopening, and first-run setup without the removed shared-variable picker.

All packaged Python files and menu scripts are syntax checked. The release ZIP
is checked for archive corruption. Source code and tests are included.

## Live validation limit

Launching `D:/Houdini 22.0.459/bin/hython.exe` failed before Python execution with
Windows error 623: Illegal System DLL Relocation. Actual Houdini-native ramp,
parameter, HDA, bgeo and USD roundtrips are therefore **not claimed as tested**.
Mocks verify the addon boundaries; they cannot establish Houdini's runtime behavior.
Real Poly Haven browsing/downloads, interactive dragging and rendering also
remain unverified in this environment.

Run `tests/verify_in_houdini.py` and `tests/verify_updates_in_houdini.py` with a
working hython, or execute one from Houdini's Python Shell with
`exec(compile(open(path).read(), path, 'exec'), {'__file__': path, '__name__': '__main__'})`.
Set `path` to its full filename. The script creates temporary test nodes and
files to check native wrangle code, hidden strings, variable paths, expressions,
color ramp positions/bases/values, bgeo references and USD references.

## Scope of preservation

New snapshots use Houdini `saveItemsToFile`/`loadItemsFromFile` and never run
SoulAssetLib's parameter-path remapping pass. Digital asset library files remain
opaque originals. Native node snapshots request HDA fallback definitions;
retain the original HDA library when its complete definition is required.
Legacy snapshots with an explicit dependency bundle retain their original
dependency remapping, to remain compatible with those existing assets.

Houdini Data recipe libraries use Houdini's existing Recipes menus for applying
node/parameter presets. SoulAssetLib's saved node snapshots recreate nodes.
Plain ASE swatches remain supported; saving a ramp holder captures its complete
native setup, so nonuniform positions and interpolation are not discarded.

Official API references:

- https://www.sidefx.com/docs/houdini/hom/hou/OpNode.html
- https://www.sidefx.com/docs/houdini/hom/hou/data.html
- https://www.sidefx.com/docs/houdini/network/recipes.html

The new native update/discovery script also checks actual HDA installation,
staged HDA definition updates, preservation of the separate source HDA, locked
state, new-instance contents and material card identity. Its launch was attempted
again for this update; hython still fails with Windows error 623 before Python
executes. No native Houdini success is claimed.
