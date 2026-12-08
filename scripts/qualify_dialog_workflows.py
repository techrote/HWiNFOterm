"""Qualify dialog editing/navigation through the ordinary TUI loop and a PTY.

Uses 100 synthetic readings, including two 128-character keys with a common
prefix. No HWiNFO mapping, Windows input, performance or endurance claim is made.
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def write(path, value):
    pending = path.with_suffix('.tmp')
    pending.write_text(json.dumps(value, indent=2, ensure_ascii=True) + '\n', encoding='utf-8')
    pending.replace(path)


def worker(root, state, report):
    sys.path.insert(0, str(root / 'src'))
    from dataclasses import replace
    from hwinfo_term.config import DEFAULT_CONFIG
    from hwinfo_term.hwinfo import Snapshot
    from hwinfo_term.model import demo_snapshot
    from hwinfo_term.tui import TUIApp
    config = copy.deepcopy(DEFAULT_CONFIG)
    config.update(cards_initialized=True, history_initialized=True, cards_keys=[], colour_mode='mono')
    app = TUIApp(state, config, demo=True)
    reading = demo_snapshot(1).readings['demo:cpu_temp']
    first, wanted = 'x' * 127 + 'A', 'x' * 127 + 'B'
    snapshot = Snapshot(1, {first: replace(reading, key=first, label='Alpha', value=60),
                            wanted: replace(reading, key=wanted, label='Beta', value=60)})
    snapshot.readings.update({f'fixture:{index:03}': replace(reading, key=f'fixture:{index:03}', label=f'Z metric {index:03}')
                             for index in range(98)})
    class FixtureReader:
        def start(self):
            app.store.ingest(snapshot)
            app.store.notify_update(app._source_updated.set)
        def stop(self):
            pass
    app.reader = FixtureReader()
    app.view = 'cards'
    original = app._render_frame
    count = 0
    def capture(width, height, records, status):
        nonlocal count
        original(width, height, records, status)
        count += 1
        write(report, {'frame': count, 'overlay': app.overlay, 'view': app.view,
                       'query': app.overlay_query, 'filter': app.filter_text,
                       'cards': app.config['cards_keys'], 'watches': len(app.config['watches']),
                       'settings_field': app.settings_index, 'watch_field': app.watch_form_field,
                       'palette_index': app.overlay_index, 'candidate_index': app.cards_candidate_index,
                       'command_count': len(app._filtered_commands()), 'candidate_count': len(app._card_candidates(records)),
                       'page_sizes': app._page_sizes, 'scroll': app.tile_scroll,
                       'hidden': bool(app.config.get('chrome_hidden')),
                       'hits_within_terminal': all(0 <= hit.x and hit.x + hit.width <= width and
                                                   0 <= hit.y and hit.y + hit.height <= height for hit in app.hits),
                       'rows': [''.join(cell.char for cell in row).rstrip() for row in app.previous_frame]})
    app._render_frame = capture
    return app.run()


def qualify(root, output):
    import fcntl
    import pty
    import select
    import struct
    import termios
    wanted = 'x' * 127 + 'B'
    query = 'key:' + wanted
    module_hashes = {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                     for path in sorted((root / 'src/hwinfo_term').glob('*.py'))}
    report = {'source_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip(),
              'source_dirty': bool(subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=no'], cwd=root, text=True).strip()),
              'synthetic': True, 'real_hwinfo_qualified': False, 'cases': [],
              'module_sha256': module_hashes,
              'harness_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'python': sys.version.split()[0], 'platform': sys.platform}
    with tempfile.TemporaryDirectory(prefix='HWiNFOterm-dialog-') as temporary:
        for width, height in ((40, 10), (100, 30)):
            state = Path(temporary) / str(width)
            state.mkdir()
            frame_path = state / 'frame.json'
            master, slave = pty.openpty()
            previous = termios.tcgetattr(slave)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', height, width, 0, 0))
            process = subprocess.Popen([sys.executable, '-u', __file__, '--worker', '--root', str(root),
                                        '--state', str(state), '--output', str(frame_path)],
                                       stdin=slave, stdout=slave, stderr=slave,
                                       env=dict(os.environ, TERM='xterm-256color', PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1'),
                                       start_new_session=True)
            frame, witnesses, transcript = {}, [], b''
            def drain():
                nonlocal frame, transcript
                ready, _, _ = select.select([master], [], [], .05)
                if ready:
                    transcript = (transcript + os.read(master, 65536))[-65536:]
                if frame_path.exists():
                    frame = json.loads(frame_path.read_text())
            def step(label, keys, predicate):
                before = frame.get('frame', 0)
                if keys:
                    os.write(master, keys)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and process.poll() is None:
                    drain()
                    if frame.get('frame', 0) > before and predicate(frame):
                        assert frame['hits_within_terminal'], f'{label}: pointer region escaped the terminal'
                        assert 'DEMO' in frame['rows'][0] or 'SIMULATED DATA' in frame['rows'][0], f'{label}: source marker hidden'
                        witnesses.append({'step': label, **frame})
                        return
                raise AssertionError(f'{width}x{height}/{label}: {frame}')
            try:
                step('initial cards', b'', lambda f: f['view'] == 'cards')
                step('open card picker', b'n', lambda f: f['overlay'] == 'cards_edit')
                step('paste exact key', b'\x1b[200~' + query.encode() + b'\x1b[201~',
                     lambda f: f['query'] == query and any('Beta' in row for row in f['rows']))
                step('assign Beta', b'\r', lambda f: f['overlay'] is None and f['cards'] == [wanted])
                step('open catalog filter', b'/', lambda f: f['overlay'] == 'filter')
                step('paste full filter', b'\x1b[200~' + query.encode() + b'\x1b[201~', lambda f: f['query'] == query)
                step('apply exact filter', b'\r', lambda f: f['overlay'] is None and f['filter'] == query)
                step('open settings', b'\x1bOR', lambda f: f['overlay'] == 'settings')
                step('reject invalid stale timeout', b'\t\x01-1\r',
                     lambda f: f['settings_field'] == 1 and 'Stale timeout must be from 1 to 120' in f['rows'][-1])
                step('correct and apply settings', b'\x0110\r', lambda f: f['overlay'] is None)
                step('open threshold watch', b'w', lambda f: f['overlay'] == 'watch_form')
                step('reject invalid trigger', b'\x01-\x13',
                     lambda f: f['watch_field'] == 0 and 'Trigger must be a finite number' in f['rows'][-1])
                step('correct and save watch', b'\x0190\x13', lambda f: f['overlay'] is None and f['watches'] == 1)
                step('hide header and reopen watch', b'\x1bOQw', lambda f: f['hidden'] and f['overlay'] == 'watch_form')
                step('validation with hidden header', b'\x01-\x13',
                     lambda f: 'Trigger must be a finite number' in f['rows'][-1] and 'DEMO' in f['rows'][0])
                step('cancel unsaved draft', b'\x1b', lambda f: f['overlay'] is None and f['watches'] == 1)
                step('open command palette', b'\x1bOQ\x10', lambda f: not f['hidden'] and f['overlay'] == 'palette')
                step('last command', b'\x1b[F', lambda f: f['palette_index'] == f['command_count'] - 1)
                step('first command', b'\x1b[H', lambda f: f['palette_index'] == 0)
                step('page commands', b'\x1b[6~', lambda f: f['palette_index'] == f['page_sizes']['palette'])
                step('find and open help', b'\x01Help\r', lambda f: f['view'] == 'help' and f['overlay'] is None)
                step('page help without skipped rows', b'\x1b[6~', lambda f: f['scroll']['help'] == f['page_sizes']['help'])
                step('end of help', b'\x1b[F', lambda f: 'fallback for missing HWiNFO' in '\n'.join(f['rows']))
                step('first help page', b'\x1b[H', lambda f: f['scroll']['help'] == 0)
                step('browse all card candidates', b'8n', lambda f: f['overlay'] == 'cards_edit')
                step('last card candidate', b'\x1b[F', lambda f: f['candidate_index'] == f['candidate_count'] - 1)
                step('first card candidate', b'\x1b[H', lambda f: f['candidate_index'] == 0)
                step('page card candidates', b'\x1b[6~', lambda f: f['candidate_index'] == f['page_sizes']['cards_edit'])
                step('cancel candidate browsing', b'\x1b', lambda f: f['overlay'] is None and f['cards'] == [wanted])
                os.write(master, b'q')
                deadline = time.monotonic() + 3
                while process.poll() is None and time.monotonic() < deadline:
                    drain()
                assert process.wait(1) == 0
                assert termios.tcgetattr(slave) == previous
                assert b'Traceback' not in transcript
                config = json.loads((state / 'config.json').read_text())
                assert config['cards_keys'] == [wanted] and config['filter_text'] == query
                assert config['stale_after'] == 10 and len(config['watches']) == 1
                report['cases'].append({'columns': width, 'rows': height, 'exit_code': process.returncode,
                                         'terminal_restored': True, 'witnesses': witnesses})
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                os.close(master)
                os.close(slave)
    report['result'] = 'pass'
    report['scope'] = 'Short synthetic POSIX PTY keyboard workflows; no live HWiNFO, native Windows, performance or endurance claim.'
    current_hashes = {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                      for path in sorted((root / 'src/hwinfo_term').glob('*.py'))}
    if current_hashes != module_hashes:
        raise RuntimeError('Source changed during qualification')
    output.parent.mkdir(parents=True, exist_ok=True)
    write(output, report)
    print(json.dumps({'result': 'pass', 'cases': len(report['cases']), 'steps': sum(len(c['witnesses']) for c in report['cases'])}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT, help='Source checkout to qualify; defaults to this checkout')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--state', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        raise SystemExit(worker(args.root, args.state, args.output))
    if os.name != 'posix':
        parser.error('this qualification requires a POSIX pseudo-terminal')
    qualify(args.root, args.output)
