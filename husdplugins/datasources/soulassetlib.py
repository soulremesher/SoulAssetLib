"""Houdini asset-gallery data sources backed by SoulAssetLib's library index.

Loaded by Houdini from HOUDINI_PATH (``husdplugins/datasources``). ``soulassetlib:``
serves models to the Asset Catalog / Paint Instances gallery; ``soulassetlib:materials``
serves materials to the Material LOP gallery / Material Linker. Dropping an item
bakes its USD on demand through the open browser.
"""

import json
import os

import husd

# Duplicated from asset_tree._GROUP_SEP (kept in sync) rather than imported —
# asset_tree pulls in PySide, which this husd plugin must not load.
_GROUP_SEP = ' — '
# the scanner stores the asset TYPE under metadata['tags'] — uniform per gallery, useless as a filter
_TYPE_TAGS = frozenset(('model', 'material', 'texture', 'folder', 'palette', 'hdri', 'atlas', 'plant', 'node'))


class SoulAssetLibDataSource(husd.datasource.DataSource):
    def __init__(self, source_identifier, args):
        super().__init__(source_identifier, args)
        self._materials = source_identifier.startswith('soulassetlib:materials')
        self._entries = {}
        self._folders = {}
        self._parents = {}
        self._children = {}
        self._key = None
        self._refresh()

    @staticmethod
    def canHandle(source_identifier):
        return source_identifier.startswith('soulassetlib:')

    def _catalog(self):
        from soul_asset_browser import usd_catalog
        return usd_catalog

    def _refresh(self):
        self._variants = {}
        self._prims = {}
        self._labels = {}
        self._pending_thumbs = {}
        try:
            cat = self._catalog()
            self._key = cat.source_key()
            if self._materials:
                self._entries = {cat.material_item_id(e): e for e in cat.material_entries()}
            else:
                self._entries = {}
                for e in cat.model_entries():
                    base = cat.item_id(e)
                    # Resolve existing USD once per FBX entry so pack & variant
                    # queries do not re-stat cache directories twice per asset.
                    is_fbx = (cat.is_gallery_model(e)
                              and os.path.splitext(e.metadata.get('file', ''))[1].lower() == '.fbx')
                    usd = cat.existing_usd(e) if is_fbx else ''
                    # a baked kit fans into one card per model, the same
                    # one-entry-many-cards shape as variants but keyed on prim
                    prims = cat.pack_card_paths(e, usd=usd) if (not is_fbx or usd) else []
                    if prims:
                        labels = cat.pack_card_labels(prims)
                        thumbs = cat.pack_thumbnail_paths(e, prims)
                        for prim in prims:
                            iid = '{}|prim:{}'.format(base, prim)
                            self._entries[iid] = e
                            self._prims[iid] = prim
                            self._labels[iid] = labels[prim]
                            jpg = thumbs.get(prim, '')
                            if jpg and not os.path.isfile(jpg):
                                self._pending_thumbs[iid] = jpg
                        self._entries[base] = e   # the assembly itself
                        continue
                    names = cat.variant_card_names(e, usd=usd) if (not is_fbx or usd) else []
                    # one card per variant, all sharing the entry's single baked USD
                    for vn in names:
                        iid = '{}|var:{}'.format(base, vn)
                        self._entries[iid] = e
                        self._variants[iid] = vn
                    if not names or cat.wants_whole_card(e):
                        self._entries[base] = e
        except Exception:
            self._entries = {}
        self._index_tags()
        self._build_tree()
        self._fav_stamp = self._safe_fav_stamp()
        self._starred = self._starred_now()

    def _index_tags(self):
        # gallery filters match exact strings: one spelling per tag, a Title-case label beating the lowercase keyword
        raw = {i: self._tags_of(e) for i, e in self._entries.items()}
        canon = {}
        for tags in raw.values():
            for t in tags:
                k = t.lower()
                if k not in canon or (canon[k] == k and t != k):
                    canon[k] = t
        self._item_tags = {i: sorted({canon[t.lower()] for t in tags}) for i, tags in raw.items()}
        self._all_tags = sorted(canon.values())

    def _build_tree(self):
        from soul_asset_browser.libraries.base import is_writable_library
        self._folders = {}
        self._parents = {}
        self._children = {}
        for iid, e in self._entries.items():
            lib = getattr(e.library, 'name', '')
            lib_folder = 'folder|{}|'.format(lib)
            self._add_folder(lib_folder, lib or 'Library', '')
            # A vendor reader (GSG/Quixel/Fab/KB3D…) stamps metadata['_reader']
            # and gives productCode/collection_label real pack-name semantics —
            # same signal libraries.base.asset_delete_kind already keys off of.
            # Without it (a generic read-only library, e.g. a shared NAS folder
            # someone ticked "Read-Only Library" on in the Inspector),
            # libraries/user.py's scanner stamps productCode with the raw
            # relative directory path, so grouping by it would flatten real
            # subfolders into one ugly literal-path label — folder_path is the
            # real hierarchy there just as much as in a writable library.
            has_vendor_grouping = bool((e.metadata or {}).get('_reader'))
            if is_writable_library(e.library) or not has_vendor_grouping:
                parent = self._folder_path_chain(lib_folder, lib, e)
            else:
                parent = self._collection_chain(lib_folder, lib, e)
            self._parents[iid] = parent
            self._children.setdefault(parent, []).append(iid)

    def _add_folder(self, fid, label, parent):
        if fid not in self._folders:
            self._folders[fid] = label
            self._parents[fid] = parent
            self._children.setdefault(parent, []).append(fid)

    def _folder_path_chain(self, parent, lib, e):
        """Real directory hierarchy, one node per level, no collapsing —
        mirrors asset_tree._build_folder_tree, which shows a library's own
        layout exactly as organized rather than eliding thin levels. Used for
        writable libraries and for read-only libraries with no vendor reader
        (see _build_tree) — both have a real folder_path hierarchy to show."""
        from soul_asset_browser.libraries.base import rel_dir
        root = getattr(e.library, 'root', '') or ''
        rel = rel_dir(e.folder_path or '', root)
        if not rel:
            return parent
        acc = ''
        for part in rel.split('/'):
            acc += '/' + part
            fid = 'folder|{}|{}'.format(lib, acc)
            self._add_folder(fid, part, parent)
            parent = fid
        return parent

    def _collection_chain(self, parent, lib, e):
        """Vendor-detected read-only library (GSG/Quixel/Fab/…): group by the
        vendor's own pack code, mirroring asset_tree._rebuild's non-user
        branch — folder_path there is each asset's own extraction directory
        (effectively one asset per folder), not a meaningful category, so it
        plays no part here. No Type level: model_entries()/material_entries()
        already split by type, so every entry reaching this data source is a
        single homogeneous type."""
        meta = e.metadata or {}
        pc = meta.get('productCode', 'Other')
        label = meta.get('collection_label', pc)
        if _GROUP_SEP in label:
            group_name, sub_label = label.split(_GROUP_SEP, 1)
            gid = 'folder|{}|grp:{}'.format(lib, group_name)
            self._add_folder(gid, group_name, parent)
            parent = gid
            fid = 'folder|{}|grp:{}|pc:{}'.format(lib, group_name, pc)
            label = sub_label
        else:
            fid = 'folder|{}|pc:{}'.format(lib, pc)
        self._add_folder(fid, label, parent)
        return fid

    def _safe_fav_stamp(self):
        try:
            return self._catalog().favorites_stamp()
        except Exception:
            return None

    def _starred_now(self):
        try:
            cat = self._catalog()
            return frozenset(i for i, e in self._entries.items() if cat.is_starred(e))
        except Exception:
            return frozenset()

    def isValid(self):
        return True

    def isReadOnly(self):
        # stays True on purpose: it gates delete/rename, not stars —
        # star editing is enabled separately via supportsAnnotations (H22+)
        return True

    def supportsAnnotations(self):
        return True

    def isStarred(self, item_id):
        return item_id in self._starred

    def setIsStarred(self, item_id, isstarred):
        e = self._entries.get(item_id)
        if e is None:
            return False
        try:
            changed = self._catalog().set_starred(e, isstarred)
        except Exception:
            return False
        if changed:
            self._fav_stamp = self._safe_fav_stamp()
            self._starred = (self._starred | {item_id}) if isstarred else (self._starred - {item_id})
        return changed

    def infoHtml(self):
        return '<html><body><p align="center">SoulAssetLib library — {} {}</p></body></html>'.format(
            len(self._entries), 'materials' if self._materials else 'models')

    def itemIds(self):
        return list(self._entries) + list(self._folders)

    def childItemIds(self, item_id):
        return list(self._children.get(item_id or '', []))

    def parentId(self, item_id):
        return self._parents.get(item_id, '')

    def _thumbs_landed(self):
        """Pack cards whose own picture has appeared since the last check — the
        background render chain has no other way of reaching the gallery."""
        done = [i for i, jpg in self._pending_thumbs.items() if os.path.isfile(jpg)]
        for i in done:
            self._pending_thumbs.pop(i, None)
        return done

    def updatedItemIds(self):
        landed = self._thumbs_landed()
        try:
            if self._catalog().source_key() == self._key:
                stamp = self._safe_fav_stamp()
                if stamp == self._fav_stamp:
                    return landed
                self._fav_stamp = stamp
                before, self._starred = self._starred, self._starred_now()
                return list(before ^ self._starred) + landed
        except Exception:
            return landed
        before = set(self._entries) | set(self._folders)
        self._refresh()
        return list(set(self._entries) | set(self._folders) | before)   # retained ids may have new tags/thumbnails after a rescan

    def sourceTypeName(self, item_id):
        return '' if item_id in self._folders else 'sidefx_usd_file_source'

    def typeName(self, item_id):
        # husd.assetutils reads this as the drop payload's assettype: 'material'
        # routes to /materials/<name> and binds, anything else to the asset generator.
        if item_id in self._folders:
            return 'folder'
        return 'material' if self._materials else 'asset'

    def label(self, item_id):
        if item_id in self._folders:
            return self._folders[item_id]
        e = self._entries.get(item_id)
        if e is None:
            return ''
        label = self._labels.get(item_id)
        if label:
            return label
        var = self._variants.get(item_id)
        return '{} {}'.format(e.name, var) if var else e.name

    @staticmethod
    def _tags_of(e):
        from soul_asset_browser.libraries.base import normalize_tags
        meta = e.metadata or {}
        tags = set(normalize_tags(meta.get('tags'), _TYPE_TAGS))
        tags.add(getattr(e.library, 'name', ''))
        if meta.get('_reader'):
            tags.update(meta.get('collection_label', meta.get('productCode', '')).split(_GROUP_SEP))
        return sorted(t for t in tags if t)

    def tags(self, item_id):
        return self._all_tags if not item_id else self._item_tags.get(item_id, [])

    def thumbnail(self, item_id):
        e = self._entries.get(item_id)
        if e is None:
            return None
        cat = self._catalog()
        prim = self._prims.get(item_id)
        # the pack's own picture until this model's render lands (48 renders
        # can't hold up the gallery) — the target path exists before the file does
        path = (prim and cat.pack_thumbnail_path(e, prim)) or ''
        if not path or not os.path.isfile(path):
            path = cat.thumbnail_path(e)
        try:
            with open(path, 'rb') as fh:
                return fh.read()
        except OSError:
            return None

    def _source_file(self, e):
        if not self._materials:
            # forward slashes: Houdini's viewport-drop HUD evals this path inside
            # a stringified dict, and backslash escapes (\S, \0 …) warn or raise
            f = e.metadata.get('file', '') or next(
                (l['fbx'] for v in e.metadata.get('vars') or []
                 for l in v.get('lods', []) if l.get('fbx')), '')
            return f.replace('\\', '/')
        from soul_asset_browser.asset_loader import material_textures
        return next((p for _c, p in sorted(material_textures(e).items()) if p), '')

    def modificationDate(self, item_id):
        e = self._entries.get(item_id)
        try:
            return int(os.path.getmtime(self._source_file(e)))
        except Exception:
            return 0

    def prepareItemForUse(self, item_id):
        e = self._entries.get(item_id)
        if e is None:
            return 'Unknown SoulAssetLib item'
        cat = self._catalog()
        try:
            if self._materials:
                cat.ensure_material_usd(e)
            else:
                cat.ensure_usd(e)
        except Exception as exc:
            return str(exc)
        return ''

    def _abs_path(self, e):
        """Absolute cache path — what stat/freshness needs, before relativizing."""
        if e is None:
            return ''
        cat = self._catalog()
        return cat.material_usd_path(e) if self._materials else cat.usd_path(e)

    def filePath(self, item_id):
        # written straight into the scene, so hand Houdini the $VAR form
        cat = self._catalog()
        return cat.reference_path(
            self._card_path(item_id) or
            self._abs_path(self._entries.get(item_id))).replace('\\', '/')

    def _card_path(self, item_id):
        """A pack card's own file — the model, not the kit.

        The Stage Manager's asset drop keeps the file path and DISCARDS the prim
        (`stagemanager/model.py`, H22.0.368: its mimeType.asset branch sets
        REF_FILE_PATH and the variant sets, never REF_PRIM_PATH), so a card that
        addressed itself as a prim inside the pack composed all 48 buildings.
        Its own file also earns it a row in the Stage Manager tree, without which
        selecting the building raises inside `getIndexForPath`."""
        prim = self._prims.get(item_id)
        if not prim:
            return ''
        usd = self._abs_path(self._entries.get(item_id))
        return self._catalog().pack_card_file(usd, prim) if usd else ''

    def blindData(self, item_id):
        e = self._entries.get(item_id)
        if self._materials:
            prim = self._catalog().material_prim_path(e) if e else ''
            # 'name' is what husd turns into the destination /materials/<name>
            return json.dumps({'name': prim.rsplit('/', 1)[-1], 'refprimpath': prim,
                               'variants': {}}).encode('ascii')
        usd = self._abs_path(e)   # NOT filePath(): a $VAR path never passes isfile
        root = self._catalog().component_root(usd) if usd and os.path.isfile(usd) else ''
        prim = self._prims.get(item_id)
        if prim:
            # reference just this model out of the pack; its materials live
            # inside it, so the binding survives (usd_baker._wire_pack_materials).
            # Against the card's own file (_card_path) the model is the DEFAULT
            # prim, so the path is its leaf, not where it sits inside the kit.
            if self._card_path(item_id):
                prim = '/' + prim.rsplit('/', 1)[-1]
            return json.dumps({'primpath': prim, 'refprimpath': prim,
                               'variants': {}}).encode('ascii')
        var = self._variants.get(item_id)
        variants = {'geo': var} if var else {}
        return json.dumps({'primpath': root, 'refprimpath': root, 'variants': variants}).encode('ascii')

    def ownsFile(self, item_id):
        return False


def _default_gallery_to_soulassetlib():
    import hou
    if not hou.ui.sharedLayoutDataSource().isValid():
        hou.ui.setSharedLayoutDataSource(hou.AssetGalleryDataSource('soulassetlib:'))


def registerDataSources(manager):
    manager.registerDataSource('SoulAssetLib Library', SoulAssetLibDataSource)
    import hou
    if hou.isUIAvailable():
        import hdefereval
        hdefereval.executeDeferred(_default_gallery_to_soulassetlib)
