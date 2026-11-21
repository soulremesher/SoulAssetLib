"""Poly Haven API, download planning and transactional local publication (Qt-free)."""
from dataclasses import dataclass, asdict
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import ssl
import threading
import time
import zlib
from urllib.parse import urlparse, unquote, urlencode, parse_qsl, urlunparse
from urllib.request import Request, build_opener, HTTPSHandler, HTTPRedirectHandler
from urllib.error import HTTPError, URLError

from ._version import __version__

API = 'https://api.polyhaven.com'
WEBSITE = 'https://polyhaven.com'
MANIFEST = 'soulassetlib-polyhaven.json'
TYPES = {0: 'hdris', 1: 'textures', 2: 'models'}
CHANNELS = {'diffuse': 'basecolor', 'diff': 'basecolor', 'albedo': 'basecolor',
            'basecolor': 'basecolor', 'rough': 'roughness', 'roughness': 'roughness',
            'nor_gl': 'normal', 'normal': 'normal', 'normalgl': 'normal',
            'disp': 'displacement', 'displacement': 'displacement',
            'metal': 'metalness', 'metallic': 'metalness', 'metalness': 'metalness',
            'ao': 'ao', 'arm': 'arm', 'bump': 'bump', 'spec': 'specular',
            'opacity': 'opacity', 'alpha': 'opacity', 'emission': 'emissive'}
from .polyhaven_paths import PREFERRED_MAP_CHOICES

IMAGES = ('png', 'jpg', 'exr', 'tif', 'tiff', 'jpeg')
MODELS = ('gltf', 'glb', 'fbx', 'obj', 'blend', 'usd', 'usdc', 'usda')

_TEXTURE_CHANNEL_TOKENS = {
    'diffuse': 'basecolor', 'diff': 'basecolor', 'albedo': 'basecolor',
    'basecolor': 'basecolor', 'base_color': 'basecolor', 'col': 'basecolor', 'color': 'basecolor',
    'nor_gl': 'normal', 'nor_dx': 'normal', 'normal': 'normal', 'normalgl': 'normal',
    'normaldx': 'normal', 'nor': 'normal', 'nrm': 'normal',
    'rough': 'roughness', 'roughness': 'roughness', 'rgh': 'roughness',
    'metal': 'metalness', 'metallic': 'metalness', 'metalness': 'metalness', 'mtl': 'metalness',
    'disp': 'displacement', 'displacement': 'displacement', 'height': 'displacement',
    'ao': 'ao', 'ambientocclusion': 'ao', 'occ': 'ao',
    'arm': 'arm', 'orm': 'arm', 'rma': 'arm',
    'bump': 'bump', 'bmp': 'bump',
    'spec': 'specular', 'specular': 'specular', 'refl': 'specular',
    'opacity': 'opacity', 'alpha': 'opacity', 'mask': 'opacity',
    'emission': 'emissive', 'emissive': 'emissive', 'emit': 'emissive',
}


def infer_texture_channel(path: str) -> str:
    """Infer canonical PBR channel name from a texture filename/path (empty if not an image)."""
    p = PurePosixPath(str(path).replace('\\', '/'))
    ext = p.suffix.lstrip('.').lower()
    if ext not in IMAGES:
        return ''
    stem = p.stem.lower()
    for compound in ('nor_gl', 'nor_dx', 'base_color', 'ambient_occlusion'):
        if compound in stem:
            return _TEXTURE_CHANNEL_TOKENS.get(compound, _TEXTURE_CHANNEL_TOKENS.get(compound.replace('_', ''), ''))
    tokens = [t for t in re.split(r'[_\-\s\.]+', stem) if t]
    for tok in reversed(tokens):
        if tok in _TEXTURE_CHANNEL_TOKENS:
            return _TEXTURE_CHANNEL_TOKENS[tok]
    return 'texture'


def option_channels(option) -> list:
    """Return ordered unique texture map channels present in *option*."""
    if not option or not getattr(option, 'files', None):
        return []
    present = {f.channel for f in option.files if getattr(f, 'channel', '')}
    order = [k for k, _ in PREFERRED_MAP_CHOICES]
    ordered = [k for k in order if k in present]
    for ch in sorted(present):
        if ch not in ordered:
            ordered.append(ch)
    return ordered


def filter_option_files(option, allowed_channels) -> 'Option':
    """Return a copy of *option* keeping geometry/non-map files plus *allowed_channels*."""
    if not option or allowed_channels is None:
        return option
    allowed = set(allowed_channels)
    kept = []
    for f in option.files:
        ch = getattr(f, 'channel', '') or ''
        is_primary = bool(option.primary and f.path == option.primary)
        if is_primary or not ch or ch in allowed:
            kept.append(f)
    if not kept:
        kept = list(option.files)
    return Option(option.resolution, option.format, tuple(kept), option.primary)


class Cancelled(Exception):
    pass


def asset_id(value):
    value = value.strip()
    if '://' in value:
        url = urlparse(value)
        if url.scheme != 'https' or url.hostname not in ('polyhaven.com', 'www.polyhaven.com'):
            raise ValueError('Use a Poly Haven asset page URL or asset ID.')
        match = re.fullmatch(r'(?:/[a-z]{2}(?:-[A-Za-z]{2})?)?/a/([A-Za-z0-9_-]+)/?', url.path)
        if not match:
            raise ValueError('Open an asset page, such as https://polyhaven.com/a/asset_name.')
        value = match[1]
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,150}', value):
        raise ValueError('Invalid Poly Haven asset ID.')
    return value


def checked_url(url):
    parsed = urlparse(url)
    host = parsed.hostname or ''
    if (parsed.scheme != 'https' or parsed.username or parsed.password or parsed.port not in (None, 443)
            or not any(host == domain or host.endswith('.' + domain)
                       for domain in ('polyhaven.com', 'polyhaven.org'))):
        raise ValueError('Unsupported Poly Haven download URL.')
    return url


from .polyhaven_paths import safe_relative, local_path


class _Redirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        checked_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Client:
    def __init__(self, cancel=None, opener=None):
        self.cancel = cancel or threading.Event()
        context = ssl.create_default_context()
        self.opener = opener or build_opener(_Redirects(), HTTPSHandler(context=context))
        self._cache = {}

    def check_cancel(self):
        if self.cancel.is_set():
            raise Cancelled('Download cancelled. Completed files are kept for retry.')

    def open(self, url, accept_encoding='identity'):
        checked_url(url)
        for attempt in range(3):
            self.check_cancel()
            try:
                return self.opener.open(Request(url, headers={
                    'User-Agent': 'SoulAssetLib/' + __version__,
                    'Accept-Encoding': accept_encoding}), timeout=20)
            except (HTTPError, URLError, TimeoutError, socket.timeout) as exc:
                delay = 2 ** attempt
                if isinstance(exc, HTTPError):
                    if exc.code not in (429, 500, 502, 503, 504):
                        raise RuntimeError('Poly Haven returned HTTP {}.'.format(exc.code)) from exc
                    retry = exc.headers.get('Retry-After', '')
                    if retry.isdigit():
                        delay = max(delay, int(retry))
                if attempt == 2 or delay > 30:
                    raise RuntimeError('Poly Haven is unavailable or rate limited. Please retry later.') from exc
                if self.cancel.wait(delay):
                    self.check_cancel()

    def json(self, endpoint):
        if endpoint in self._cache:
            return self._cache[endpoint]
        with self.open(API + endpoint, accept_encoding='gzip, deflate') as response:
            raw = response.read(16 * 1024 * 1024 + 1)
            hdrs = getattr(response, 'headers', None)
            enc = (hdrs.get('Content-Encoding', '') if hdrs is not None else '').lower()
        self.check_cancel()
        if enc == 'gzip':
            data = gzip.decompress(raw)
        elif enc == 'deflate':
            data = zlib.decompress(raw)
        else:
            data = raw
        if len(data) > 16 * 1024 * 1024:
            raise ValueError('Poly Haven metadata exceeded the supported size.')
        value = json.loads(data)
        if not isinstance(value, dict):
            raise ValueError('Unexpected Poly Haven API response.')
        self._cache[endpoint] = value
        return value

    def read_bytes(self, url, max_bytes=4 * 1024 * 1024):
        """Fetch raw bytes from a validated Poly Haven URL (e.g., CDN thumbnail)."""
        with self.open(url, accept_encoding='identity') as response:
            data = response.read(max_bytes + 1)
        self.check_cancel()
        if len(data) > max_bytes:
            raise ValueError('Poly Haven asset image exceeded size limit.')
        return data

    def details(self, value, known_info=None, manifest_cache_dir=''):
        slug = asset_id(value)
        info = known_info if isinstance(known_info, dict) and 'type' in known_info else self.json('/info/' + slug)
        files = load_cached_manifest(manifest_cache_dir, slug) if manifest_cache_dir else None
        if files is None:
            files = self.json('/files/' + slug)
            if manifest_cache_dir and isinstance(files, dict):
                save_cached_manifest(manifest_cache_dir, slug, files)
        return slug, info, make_options(info, files)


@dataclass(frozen=True)
class File:
    path: str
    url: str
    size: int = 0
    md5: str = ''
    channel: str = ''


@dataclass(frozen=True)
class Option:
    resolution: str
    format: str
    files: tuple
    primary: str = ''

    @property
    def label(self):
        return '{} — {} ({:.1f} MB)'.format(self.resolution.upper(), self.format,
                                          sum(f.size for f in self.files) / 1048576)


def leaves(tree, path=()):
    if not isinstance(tree, dict):
        return
    if isinstance(tree.get('url'), str):
        yield path, tree
        return
    for key, value in tree.items():
        yield from leaves(value, path + (str(key),))


def _file(record, path=None, channel=''):
    url = checked_url(record['url'])
    name = path or unquote(PurePosixPath(urlparse(url).path).name)
    checksum = str(record.get('md5') or '').lower()
    if checksum and not re.fullmatch('[a-f0-9]{32}', checksum):
        raise ValueError('Invalid file checksum from Poly Haven.')
    return File(safe_relative(name), url, max(0, int(record.get('size') or 0)), checksum, channel)


def _dependencies(record):
    includes = record.get('include') or {}
    for path, item in leaves(includes):
        rel = '/'.join(path)
        yield _file(item, rel, channel=infer_texture_channel(rel))
        yield from _dependencies(item)


def _unique(files):
    result = {}
    for item in files:
        key = item.path.casefold()
        if key in result and result[key].url != item.url:
            raise ValueError('Conflicting files in Poly Haven download: ' + item.path)
        result.setdefault(key, item)
    return tuple(result.values())


def make_options(info, tree):
    kind = info.get('type')
    if kind not in TYPES:
        raise ValueError('Unsupported Poly Haven asset type.')
    options, maps = [], {}
    for keys, record in leaves(tree):
        res = next((k.lower() for k in keys if re.fullmatch(r'\d+k', k, re.I)), None)
        if not res:
            continue
        ext = PurePosixPath(urlparse(record['url']).path).suffix.lstrip('.').lower()
        if kind == 0 and ext in ('hdr', 'exr') and keys[0].lower() == 'hdri':
            item = _file(record)
            options.append(Option(res, ext.upper(), (item,), item.path))
        elif kind == 2 and ext in MODELS:
            item = _file(record)
            options.append(Option(res, ext.upper(), _unique([item, *_dependencies(record)]), item.path))
        elif kind == 1 and ext in IMAGES:
            channel = CHANNELS.get(keys[0].lower())
            if channel:
                maps.setdefault(res, {}).setdefault(channel, {})[ext] = record
    for res, channels in maps.items():
        formats = sorted({fmt for variants in channels.values() for fmt in variants})
        for preferred in formats:
            selected = []
            for channel, variants in sorted(channels.items()):
                fmt = next(f for f in (preferred, *IMAGES) if f in variants)
                selected.append(_file(variants[fmt], channel=channel))
            options.append(Option(res, preferred.upper() + ' preferred', _unique(selected)))
    if not options:
        raise ValueError('No supported downloadable files were returned for this asset.')
    return sorted(options, key=lambda x: (int(x.resolution[:-1]),
                                         x.format == 'BLEND', x.format))


def thumbnail_url(slug, info=None, size: int = 512, fmt: str = 'png'):
    url = (info or {}).get('thumbnail_url') or 'https://cdn.polyhaven.com/asset_img/thumbs/' + asset_id(slug) + '.png'
    parsed = urlparse(checked_url(url))
    query = dict(parse_qsl(parsed.query))
    query.update(format=fmt, width=str(int(size)), height=str(int(size)))
    return urlunparse(parsed._replace(query=urlencode(query)))


def fetch_preview_gallery(slug: str, info=None, cancel=None, cache_dir: str = '') -> list:
    """Fetch ordered carousel preview image URLs for *slug* from Poly Haven.

    Returns a list of ``checked_url``-verified HTTPS image URLs starting with
    the primary render, followed by additional render angles (e.g. ``clay``,
    ``orth_front``, ``lone_monk``, etc.), and falling back safely to
    ``thumbnail_url``. Caches discovered gallery URLs for 7 days on disk.
    """
    slug = asset_id(slug)
    kind = (info or {}).get('type') if isinstance(info, dict) else None
    thumb_fmt = 'png' if kind in (1, 2) else 'jpg'
    fallback = thumbnail_url(slug, info, size=512, fmt=thumb_fmt)

    # Check disk cache first
    cache_file = None
    if cache_dir:
        try:
            cache_file = Path(cache_dir) / 'gallery' / (slug + '.json')
            if cache_file.is_file():
                cached = json.loads(cache_file.read_text(encoding='utf-8'))
                if isinstance(cached, dict) and (time.time() - float(cached.get('fetched_at', 0))) < 7 * 86400.0:
                    urls = [u for u in (cached.get('urls') or ()) if isinstance(u, str)]
                    if urls:
                        return urls
        except (OSError, ValueError, TypeError):
            pass

    urls = []
    seen_paths = set()

    def _add(raw_url: str, prefer_png: bool):
        try:
            clean_in = raw_url.replace('\\u0026', '&').replace('&amp;', '&').split('#', 1)[0]
            checked = checked_url(clean_in)
            p = urlparse(checked)
            if p.path in seen_paths:
                return
            seen_paths.add(p.path)
            q = dict(parse_qsl(p.query))
            q.pop('height', None)
            q.pop('width', None)
            q['height'] = '512'
            q['format'] = 'png' if prefer_png else 'jpg'
            urls.append(urlunparse(p._replace(query=urlencode(q))))
        except ValueError:
            pass

    try:
        client = Client(cancel=cancel)
        page_url = checked_url(f'{WEBSITE}/a/{slug}')
        with client.open(page_url, accept_encoding='gzip, deflate') as resp:
            raw = resp.read(2 * 1024 * 1024 + 1)
            if len(raw) <= 2 * 1024 * 1024:
                hdrs = getattr(resp, 'headers', None)
                enc = (hdrs.get('Content-Encoding', '') if hdrs is not None else '').lower()
                if 'gzip' in enc:
                    raw = gzip.decompress(raw)
                elif 'deflate' in enc:
                    raw = zlib.decompress(raw)
                html = raw.decode('utf-8', 'ignore')
                # Extract primary & renders for this slug (skip tiny 50px map swatches)
                pat = re.compile(
                    r'https://cdn\.polyhaven\.com/asset_img/(?:primary|renders|thumbs)/'
                    + re.escape(slug)
                    + r'(?:/[^"\'\s<>)]+|\.png(?:\?[^"\'\s<>)]*)?)',
                    re.I,
                )
                candidates = pat.findall(html)
                # Prefer primary first, then thumbs, then orthogonal / extra renders
                def _order_key(u: str):
                    low = u.lower()
                    if '/primary/' in low:
                        return (0, low)
                    if '/thumbs/' in low:
                        return (1, low)
                    if 'clay' in low:
                        return (2, low)
                    if 'orth_' in low:
                        return (3, low)
                    return (4, low)

                for cand in sorted(candidates, key=_order_key):
                    client.check_cancel()
                    # Primary/renders on models & textures stay PNG to preserve alpha transparency
                    is_model_or_mat_alpha = (kind in (1, 2)) and ('/thumbs/' in cand or '/primary/' in cand or '/renders/' in cand)
                    _add(cand, prefer_png=is_model_or_mat_alpha)
                    if len(urls) >= 8:
                        break
    except Cancelled:
        raise
    except Exception:
        pass

    if not urls:
        urls = [fallback]

    if cache_file is not None and urls:
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_file.with_name(f'{slug}.{os.getpid()}.tmp')
            tmp.write_text(json.dumps({'fetched_at': time.time(), 'urls': urls}), encoding='utf-8')
            os.replace(tmp, cache_file)
        except OSError:
            pass
    return urls


def load_cached_catalog(cache_dir, max_age_sec: float = 86400.0):
    """Return cached ``/assets`` catalog dict if fresh, else None."""
    if not cache_dir:
        return None
    root = Path(cache_dir)
    for fname in ('polyhaven_catalog_cache.json', 'catalog_v1.json'):
        path = root / fname
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(raw, dict):
                continue
            fetched = float(raw.get('fetched_at', 0))
            assets = raw.get('assets')
            if isinstance(assets, dict) and assets and (time.time() - fetched) <= max_age_sec:
                return assets
        except (OSError, ValueError, TypeError):
            pass
    return None


def save_cached_catalog(cache_dir, catalog: dict) -> None:
    """Persist ``/assets`` catalog dict atomically for instant warm startups."""
    if not cache_dir or not isinstance(catalog, dict) or not catalog:
        return
    try:
        root = Path(cache_dir)
        root.mkdir(parents=True, exist_ok=True)
        path = root / 'polyhaven_catalog_cache.json'
        tmp = root / ('polyhaven_catalog_cache.{}.{}.tmp'.format(os.getpid(), threading.get_ident()))
        tmp.write_text(json.dumps({'fetched_at': time.time(), 'assets': catalog}, separators=(',', ':')), encoding='utf-8')
        os.replace(tmp, path)
    except OSError:
        pass


def load_cached_manifest(cache_dir, slug: str, max_age_sec: float = 86400.0):
    """Return cached ``/files/<slug>`` tree if fresh, else None."""
    if not cache_dir or not slug:
        return None
    try:
        path = Path(cache_dir) / (asset_id(slug) + '.json')
        raw = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(raw, dict):
            return None
        fetched = float(raw.get('fetched_at', 0))
        files = raw.get('files')
        if isinstance(files, dict) and files and (time.time() - fetched) <= max_age_sec:
            return files
    except (OSError, ValueError, TypeError):
        pass
    return None


def save_cached_manifest(cache_dir, slug: str, files: dict) -> None:
    """Persist ``/files/<slug>`` response atomically for instant variant switching."""
    if not cache_dir or not slug or not isinstance(files, dict) or not files:
        return
    try:
        safe_slug = asset_id(slug)
        root = Path(cache_dir)
        root.mkdir(parents=True, exist_ok=True)
        path = root / (safe_slug + '.json')
        tmp = root / ('{}.{}.{}.tmp'.format(safe_slug, os.getpid(), threading.get_ident()))
        tmp.write_text(json.dumps({'fetched_at': time.time(), 'files': files}, separators=(',', ':')), encoding='utf-8')
        os.replace(tmp, path)
    except (OSError, ValueError):
        pass


def extract_categories(catalog: dict) -> dict:
    """Build ``{asset_type_int: {cat_name: count}}`` sorted by descending count."""
    by_type = {0: {}, 1: {}, 2: {}}
    if not isinstance(catalog, dict):
        return by_type
    for info in catalog.values():
        if not isinstance(info, dict):
            continue
        t = info.get('type')
        if t not in by_type:
            continue
        counts = by_type[t]
        for cat in (info.get('categories') or ()):
            if isinstance(cat, str) and cat and cat != 'all':
                counts[cat] = counts.get(cat, 0) + 1
    return {
        t: dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower())))
        for t, counts in by_type.items()
    }


def extract_category_tree(catalog: dict) -> dict:
    """Build 3-level hierarchy ``Type -> Main Category -> Subcategories`` with exact counts."""
    out = {}
    if not isinstance(catalog, dict):
        return {0: {'count': 0, 'categories': [], 'collections': []},
                1: {'count': 0, 'categories': [], 'collections': []},
                2: {'count': 0, 'categories': [], 'collections': []}}

    by_type_items = {0: [], 1: [], 2: []}
    for info in catalog.values():
        if isinstance(info, dict) and info.get('type') in by_type_items:
            by_type_items[info['type']].append(info)

    cats_by_type = extract_categories(catalog)
    for t in (0, 1, 2):
        items = by_type_items[t]
        cat_counts = cats_by_type[t]
        categories = []
        collections = []
        min_sub = 3 if len(items) >= 30 else 1

        # Build O(N) inverted index once instead of scanning all items per category
        items_by_cat = {}
        for inf in items:
            cs = inf.get('categories') or ()
            for c in cs:
                if isinstance(c, str) and c:
                    items_by_cat.setdefault(c, []).append(inf)

        for cat, cnt in cat_counts.items():
            if cat.startswith('collection:'):
                collections.append((cat, cnt))
                continue
            sub_counts = {}
            for inf in items_by_cat.get(cat, ()):
                cs = inf.get('categories') or ()
                has_other_cat = False
                for c in cs:
                    if isinstance(c, str) and c and c != cat and c != 'all' and not c.startswith('collection:'):
                        sub_counts[c] = sub_counts.get(c, 0) + 1
                        has_other_cat = True
                if not has_other_cat:
                    cs_set = set(cs)
                    for tg in (inf.get('tags') or ()):
                        if isinstance(tg, str) and tg:
                            t_low = tg.lower()
                            if t_low != cat and t_low not in cs_set:
                                sub_counts[t_low] = sub_counts.get(t_low, 0) + 1
            subs = [
                (sc, sc_cnt)
                for sc, sc_cnt in sorted(sub_counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))
                if sc_cnt >= min_sub and sc_cnt < cnt
            ][:12]
            categories.append({'name': cat, 'count': cnt, 'subcategories': subs})

        out[t] = {
            'count': len(items),
            'categories': categories,
            'collections': collections,
        }
    return out


def scan_downloaded_slugs(library_roots) -> set:
    """Return set of downloaded Poly Haven asset slugs under ``.soulassetlib/polyhaven``."""
    slugs = set()
    for root in (library_roots or ()):
        if not root:
            continue
        ph_dir = Path(root) / '.soulassetlib' / 'polyhaven'
        if not ph_dir.is_dir():
            continue
        try:
            with os.scandir(ph_dir) as it:
                for entry in it:
                    if not entry.name.endswith('.json') or entry.name.endswith('.pending.json'):
                        continue
                    try:
                        data = json.loads(Path(entry.path).read_text(encoding='utf-8'))
                        aid = data.get('asset_id') if isinstance(data, dict) else None
                        if isinstance(aid, str) and aid:
                            slugs.add(aid)
                    except (OSError, ValueError):
                        pass
        except OSError:
            pass
    return slugs


def _valid(path, item, client):
    if not path.is_file():
        return False
    if item.size and path.stat().st_size != item.size:
        return False
    if not item.md5:
        return False  # Without a server checksum, retry rather than trusting a stale partial.
    digest = hashlib.md5()
    with path.open('rb') as stream:
        while True:
            client.check_cancel()
            block = stream.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest() == item.md5


def _download(client, item, target, progress):
    client.check_cancel()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.part')
    digest, size = hashlib.md5(), 0
    try:
        with client.open(item.url) as response, temporary.open('wb') as stream:
            content_length = int(response.headers.get('Content-Length') or 0)
            while True:
                client.check_cancel()
                block = response.read(512 * 1024)
                if not block:
                    break
                size += len(block)
                stream.write(block)
                digest.update(block)
                progress(size, item.size or content_length)
        if (item.size and size != item.size) or (content_length and size != content_length):
            raise ValueError('Incomplete download: ' + item.path)
        if not size or (item.md5 and digest.hexdigest() != item.md5):
            raise ValueError('Checksum verification failed: ' + item.path)
        client.check_cancel()
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()


def download(client, slug, info, option, destination, progress=lambda *args: None):
    """Stage a complete variant on the destination volume, then atomically publish.

    Files live directly in the chosen library, with no type/asset/variant wrapper.
    Model-relative dependency paths are retained so native model links stay valid.
    Existing files are never overwritten. Interrupted downloads retain verified
    whole files in a hidden staging directory for the next attempt.
    """
    slug = asset_id(slug)
    if info.get('type') not in TYPES or not option.files:
        raise ValueError('Invalid download plan.')
    root = Path(destination).expanduser().resolve()
    if not root.is_dir():
        raise ValueError('Choose an existing download folder.')
    variant = option.resolution + '-' + re.sub('[^a-z0-9]+', '-', option.format.lower()).strip('-')
    final = root
    metadata = local_path(root, '.soulassetlib/polyhaven/' + slug + '-' + variant + '.json')
    records = [asdict(item) for item in option.files]
    reserved = {MANIFEST.casefold(), 'info.json', 'preview.png', 'download.lock'}
    for item in option.files:
        if item.path.casefold() in reserved or item.path.lower().endswith('.part'):
            raise ValueError('Asset uses a reserved download filename: ' + item.path)
        local_path(root, item.path)
    if option.primary and option.primary not in {item.path for item in option.files}:
        raise ValueError('Primary asset file is missing from its download plan.')
    fingerprint = hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest()
    if metadata.exists():
        try:
            old = json.loads(metadata.read_text(encoding='utf-8'))
            if old['fingerprint'] == fingerprint and all(
                    _valid(local_path(final, item.path), item, client) for item in option.files):
                return str(final)
        except (OSError, ValueError, KeyError):
            pass
        raise FileExistsError('This variant already exists. Choose another folder or move the existing variant before retrying.')
    # Refuse collisions before any file is published, including shared dependencies.
    existing_files = set()
    for item in option.files:
        target = local_path(root, item.path)
        if target.exists():
            if not _valid(target, item, client):
                raise FileExistsError('A different file already exists: ' + item.path)
            existing_files.add(item.path)
    staging = local_path(root, '.soulassetlib-downloads/' + slug + '-' + fingerprint[:20])
    staging.mkdir(parents=True, exist_ok=True)
    lock = staging / 'download.lock'
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise RuntimeError('This asset is already downloading. If Houdini crashed, remove its download.lock in .soulassetlib-downloads before retrying.') from exc
    os.close(fd)
    try:
        staged_files = {item.path for item in option.files if item.path not in existing_files
                        and _valid(local_path(staging, item.path), item, client)}
        remaining = sum(item.size for item in option.files
                        if item.path not in existing_files | staged_files)
        if remaining and shutil.disk_usage(root).free < remaining + 16 * 1024 * 1024:
            raise OSError('Not enough free space in the chosen download folder.')
        total = sum(item.size for item in option.files)
        done = 0
        for item in option.files:
            client.check_cancel()
            target = local_path(root if item.path in existing_files else staging, item.path)
            if item.path not in existing_files | staged_files:
                _download(client, item, target,
                          lambda count, size: progress(done + count, total, item.path))
            done += item.size or target.stat().st_size
            progress(done, total, item.path)
        preview = ''
        warnings = []
        try:
            image = File('preview.png', thumbnail_url(slug, info))
            _download(client, image, staging / image.path, lambda *args: None)
            preview = '.soulassetlib/polyhaven/' + slug + '-' + variant + '.png'
        except Cancelled:
            raise
        except Exception as exc:
            warnings.append('Preview unavailable: ' + str(exc))
        payload = {'schema': 1, 'asset_id': slug, 'info': info, 'resolution': option.resolution.upper(),
                   'format': option.format, 'primary': option.primary, 'files': records,
                   'preview': preview, 'fingerprint': fingerprint, 'warnings': warnings}
        client.check_cancel()
        metadata.parent.mkdir(parents=True, exist_ok=True)
        pending = metadata.with_suffix('.pending.json')
        pending.write_text(json.dumps(dict(payload, state='publishing')), encoding='utf-8')
        published = []
        try:
            for item in option.files:
                source, target = local_path(staging, item.path), local_path(root, item.path)
                if item.path in existing_files:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    # Windows rename refuses existing destinations. POSIX links
                    # provide the same no-clobber guarantee on that platform.
                    if os.name == 'nt':
                        os.rename(source, target)
                    else:
                        os.link(source, target)
                    published.append((source, target))
                except FileExistsError:
                    if not _valid(target, item, client):
                        raise FileExistsError('A different file already exists: ' + item.path)
            if preview:
                os.replace(staging / 'preview.png', local_path(root, preview))
            temporary = staging / MANIFEST
            temporary.write_text(json.dumps(payload, separators=(',', ':')), encoding='utf-8')
            os.replace(temporary, metadata)
        except BaseException:
            # Roll back only files created by this transaction; staged data survives.
            for source, target in reversed(published):
                if source.exists():
                    target.unlink()
                else:
                    os.rename(target, source)
            raise
        finally:
            pending.unlink(missing_ok=True)
        return str(root)
    finally:
        if lock.exists():
            lock.unlink()
