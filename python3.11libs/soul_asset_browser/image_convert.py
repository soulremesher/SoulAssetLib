"""Tiered in-process image conversion (OpenImageIO MIP-aware + QImageReader scaled decode)."""
import os
import threading


def _temp_output(output: str) -> str:
    root, ext = os.path.splitext(output)
    return '{}.{}-{}.tmp{}'.format(root, os.getpid(), threading.get_ident(), ext or '.png')


def _composite_alpha_qimage(img, bg_rgb=(30, 30, 30)):
    """Composite a QImage onto a solid studio background if it has an alpha channel."""
    try:
        try:
            from PySide6.QtCore import Qt
            from PySide6.QtGui import QColor, QImage, QPainter
            _FMT_RGB = QImage.Format.Format_RGB888
            _ANTIALIAS = QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
            _SRC_OVER = QPainter.CompositionMode.CompositionMode_SourceOver
        except ImportError:
            from PySide2.QtCore import Qt
            from PySide2.QtGui import QColor, QImage, QPainter
            _FMT_RGB = QImage.Format_RGB888
            _ANTIALIAS = QPainter.Antialiasing | QPainter.SmoothPixmapTransform
            _SRC_OVER = QPainter.CompositionMode_SourceOver

        if img is None or img.isNull() or not img.hasAlphaChannel():
            return img
        canvas = QImage(img.size(), _FMT_RGB)
        canvas.fill(QColor(*bg_rgb))
        painter = QPainter(canvas)
        painter.setRenderHints(_ANTIALIAS, True)
        painter.setCompositionMode(_SRC_OVER)
        painter.drawImage(0, 0, img)
        painter.end()
        return canvas
    except Exception:
        return img


def _qt_scaled_render(source: str, output: str, width: int, abort=None) -> bool:
    if abort and abort():
        return False
    try:
        try:
            from PySide6.QtCore import Qt, QSize
            from PySide6.QtGui import QImageReader
            _KEEP_AR = Qt.AspectRatioMode.KeepAspectRatio
            _SMOOTH = Qt.TransformationMode.SmoothTransformation
        except ImportError:
            from PySide2.QtCore import Qt, QSize
            from PySide2.QtGui import QImageReader
            _KEEP_AR = Qt.KeepAspectRatio
            _SMOOTH = Qt.SmoothTransformation

        reader = QImageReader(source)
        orig = reader.size()
        if orig.isValid() and orig.width() > 0 and orig.height() > 0:
            if orig.width() > width * 2:
                pre_w = width * 2
                pre_h = max(1, round(pre_w * orig.height() / orig.width()))
                reader.setScaledSize(QSize(pre_w, pre_h))
        img = reader.read()
        if img.isNull() or (img.width() <= 2 and img.height() <= 2):
            return False
        if img.width() > width:
            target_h = max(1, round(width * img.height() / img.width()))
            img = img.scaled(width, target_h, _KEEP_AR, _SMOOTH)
        if abort and abort():
            return False
        ext = os.path.splitext(output)[1].lower()
        fmt = 'JPEG' if ext in ('.jpg', '.jpeg') else 'PNG'
        if fmt == 'JPEG' and img.hasAlphaChannel():
            img = _composite_alpha_qimage(img)
        out_dir = os.path.dirname(output)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        tmp = _temp_output(output)
        if not img.save(tmp, fmt, 92):
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            return False
        os.replace(tmp, output)
        return os.path.isfile(output)
    except Exception:
        return False


def render(source, output, width=1024, environment=False, linear=False, abort=None):
    tmp = ''
    try:
        if abort and abort():
            return False
        if not source or not os.path.isfile(source):
            return False
        ext = os.path.splitext(source)[1].lower()
        if not environment and not linear and ext in (
            '.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tga', '.tif', '.tiff'
        ):
            if _qt_scaled_render(source, output, width, abort=abort):
                return True
            if abort and abort():
                return False

        try:
            import OpenImageIO as oiio
        except ImportError:
            oiio = None

        if oiio is not None:
            image = oiio.ImageBuf(source)
            spec = image.spec()
            if not image.has_error and spec.width >= 1 and spec.height >= 1 and spec.nchannels >= 1:
                if getattr(image, 'nmiplevels', 1) > 1:
                    best_mip = 0
                    for mip in range(1, image.nmiplevels):
                        mip_buf = oiio.ImageBuf(source, 0, mip)
                        mspec = mip_buf.spec()
                        if not mip_buf.has_error and mspec.width >= width and mspec.height >= 1:
                            best_mip = mip
                        else:
                            mip_buf.geterror()
                            break
                    if best_mip > 0:
                        image = oiio.ImageBuf(source, 0, best_mip)
                        spec = image.spec()
                full_w = spec.full_width or spec.width
                full_h = spec.full_height or spec.height
                target_width = min(width, full_w)
                target_height = max(1, round(target_width * full_h / full_w))
                keep_alpha = (spec.nchannels >= 4 and not environment)
                n_ch = 4 if keep_alpha else min(3, spec.nchannels)

                if (spec.width > target_width * 2 or spec.height > target_height * 2) and hasattr(oiio.ImageBufAlgo, 'resample'):
                    roi_mid = oiio.ROI(0, target_width * 2, 0, target_height * 2, 0, 1, 0, n_ch)
                    image = oiio.ImageBufAlgo.resample(image, interpolate=True, roi=roi_mid, nthreads=0)
                    if image.has_error:
                        image.geterror()
                        image = None
                if image is not None:
                    cur_spec = image.spec()
                    if cur_spec.width != target_width or cur_spec.height != target_height:
                        roi = oiio.ROI(0, target_width, 0, target_height, 0, 1, 0, n_ch)
                        image = oiio.ImageBufAlgo.resize(image, roi=roi, nthreads=0)
                    elif cur_spec.nchannels > n_ch:
                        image = oiio.ImageBufAlgo.channels(image, tuple(range(n_ch)), nthreads=0)
                if image is not None and image.has_error:
                    image.geterror()
                    image = None
                if image is not None and keep_alpha and image.spec().nchannels >= 4:
                    fg = oiio.ImageBufAlgo.premult(image, nthreads=0)
                    bg_spec = oiio.ImageSpec(
                        image.spec().width, image.spec().height, 4, oiio.FLOAT
                    )
                    bg = oiio.ImageBuf(bg_spec)
                    oiio.ImageBufAlgo.fill(bg, (0.015, 0.015, 0.015, 1.0))
                    comp = oiio.ImageBufAlgo.over(fg, bg, nthreads=0)
                    if not comp.has_error:
                        image = oiio.ImageBufAlgo.channels(comp, (0, 1, 2), nthreads=0)
                    else:
                        comp.geterror()
                        image = oiio.ImageBufAlgo.channels(image, (0, 1, 2), nthreads=0)
                if image is not None and image.has_error:
                    image.geterror()
                    image = None
                if image is not None:
                    if environment:
                        image = oiio.ImageBufAlgo.rangecompress(image, nthreads=0)
                    if environment or linear:
                        converted = oiio.ImageBufAlgo.colorconvert(image, 'linear', 'sRGB', nthreads=0)
                        if not converted.has_error:
                            image = converted
                        else:
                            converted.geterror()
                            image = oiio.ImageBufAlgo.pow(image, (0.454545,) * image.spec().nchannels, nthreads=0)
                        if environment and hasattr(oiio.ImageBufAlgo, 'clamp'):
                            image = oiio.ImageBufAlgo.clamp(
                                image, (0.0,) * image.spec().nchannels,
                                (1.0,) * image.spec().nchannels, nthreads=0,
                            )
                    if abort and abort():
                        return False
                    if not image.has_error:
                        out_dir = os.path.dirname(output)
                        if out_dir:
                            os.makedirs(out_dir, exist_ok=True)
                        tmp = _temp_output(output)
                        written = image.write(tmp, oiio.UINT8)
                        if written and os.path.isfile(tmp):
                            os.replace(tmp, output)
                            return os.path.isfile(output)
                        image.geterror()
                    else:
                        image.geterror()
            else:
                image.geterror()

        if tmp and os.path.isfile(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        return False
    except Exception:
        if tmp and os.path.isfile(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        return False
