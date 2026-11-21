import os
import time
import platform


def enabled() -> bool:
    return os.environ.get('SOULASSETLIB_PROFILE', '') not in ('', '0', 'false', 'False')


def now_ms() -> float:
    return time.perf_counter() * 1000.0


def _temp_dir() -> str:
    studio = os.environ.get('STUDIO', '')
    if not studio:
        try:
            import hou
            studio = hou.text.expandString('$STUDIO')
        except Exception:
            studio = ''
    if studio and '$' not in studio:
        return os.path.join(studio, '01_Projects', '06_Dev', '_Pipeline', 'Houdini', 'temp')
    return os.path.join(os.path.expanduser('~'), 'Downloads')


_CSV_HEADER = 'run_ts,machine,lib,scan_ms,entries,cache_hit,post_ms,paint_ms,total_ms\n'


def emit_report(total_ms: float, lib_timings: list, post_ms: float, paint_ms: float):
    if not lib_timings:
        return
    try:
        name_w = max((len(t[0]) for t in lib_timings), default=4)
        lines = ['SoulAssetLib PROFILE | cold-scan total: {:.0f}ms'.format(total_ms)]
        for name, ms, entries, cache_hit in lib_timings:
            label = 'cache' if cache_hit else 'scan()'
            lines.append('  {name:<{w}} {label}: {ms:>6.0f}ms ({n} entries)'.format(
                name=name, w=name_w, label=label, ms=ms, n=entries))
        lines.append('  post-process (main): {:.0f}ms'.format(post_ms))
        lines.append('  first-grid-paint:    {:.0f}ms'.format(paint_ms))
        print('\n'.join(lines))

        run_ts = time.strftime('%Y-%m-%d %H:%M:%S')
        machine = platform.node()
        temp = _temp_dir()
        os.makedirs(temp, exist_ok=True)
        path = os.path.join(temp, 'soulassetlib_profile.csv')
        write_header = not os.path.exists(path)
        with open(path, 'a', encoding='utf-8') as fh:
            if write_header:
                fh.write(_CSV_HEADER)
            for name, ms, entries, cache_hit in lib_timings:
                fh.write('{ts},{m},{lib},{ms:.0f},{n},{c},{post:.0f},{paint:.0f},{total:.0f}\n'.format(
                    ts=run_ts, m=machine, lib=name.replace(',', ' '), ms=ms, n=entries,
                    c=int(bool(cache_hit)), post=post_ms, paint=paint_ms, total=total_ms))
    except Exception:
        import traceback
        traceback.print_exc()
