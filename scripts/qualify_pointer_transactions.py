"""Narrow synthetic PTY witness for interrupted resize transactions."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]


def write(path, value):
    pending = path.with_suffix('.tmp')
    pending.write_text(json.dumps(value, indent=2, ensure_ascii=True) + '\n')
    pending.replace(path)


def worker(root, state, report):
    sys.path.insert(0, str(root / 'src'))
    from dataclasses import replace
    from hwinfo_term.config import DEFAULT_CONFIG
    from hwinfo_term.hwinfo import Snapshot
    from hwinfo_term.model import demo_snapshot
    from hwinfo_term.tui import TUIApp
    reading = demo_snapshot(1).readings['demo:cpu_temp']
    config = copy.deepcopy(DEFAULT_CONFIG)
    config.update(cards_initialized=True, history_initialized=True, cards_keys=[reading.key], history_keys=[reading.key],
                  colour_mode='mono', stale_after=30.0)
    config['watches'] = [{'id': 'synthetic', 'sensor': reading.key, 'label': 'Synthetic threshold',
                           'above': 85.0, 'below': 70.0, 'duration': 0.0, 'enabled': True, 'active': False, 'since': None}]
    app = TUIApp(state, config, demo=True)
    request = state / 'trigger-sample'
    class FixtureReader:
        def __init__(self):
            self.stopped = threading.Event()
            self.thread = threading.Thread(target=self.run, daemon=True)
        def sample(self, count, value):
            app.store.ingest(Snapshot(count, {reading.key: replace(reading, value=value)}))
            app.store.notify_update(app._source_updated.set)
        def start(self):
            self.sample(1, 60.0)
            self.thread.start()
        def run(self):
            while not self.stopped.wait(.02):
                if request.exists():
                    request.unlink()
                    self.sample(2, 90.0)
                    return
        def stop(self):
            self.stopped.set()
            self.thread.join(1.0)
    app.reader = FixtureReader()
    app.view, app.selected_sensor, app.cards_selected_index = 'cards', reading.key, 0
    app._save()
    original = app._render_frame
    count = 0
    def capture(width, height, records, status):
        nonlocal count
        original(width, height, records, status)
        count += 1
        write(report, {'frame': count, 'size': [width, height], 'overlay': app.overlay,
                       'drag': app.drag['axis'] if app.drag else None,
                       'rows_override': copy.deepcopy(app.config['history_chart_rows']),
                       'events': len(app.config['events']),
                       'handles': [{'x': h.x, 'y': h.y, 'action': h.action} for h in app.hits if h.action == 'recent_card_resize'],
                       'rows': [''.join(cell.char for cell in row).rstrip() for row in app.previous_frame]})
    app._render_frame = capture
    return app.run()


def qualify(root, output):
    import fcntl
    import pty
    import select
    import struct
    import termios
    module_hashes = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in sorted((root / 'src/hwinfo_term').glob('*.py'))}
    report = {'source_commit': subprocess.check_output(['git','rev-parse','HEAD'], cwd=root, text=True).strip(),
              'source_dirty': bool(subprocess.check_output(['git','status','--porcelain','--untracked-files=no'], cwd=root, text=True).strip()),
              'module_sha256': module_hashes, 'harness_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'python': sys.version.split()[0], 'platform': sys.platform,
              'synthetic': True, 'live_hwinfo_qualified': False, 'witnesses': []}
    with tempfile.TemporaryDirectory(prefix='HWiNFOterm-pointer-') as temporary:
        state = Path(temporary)
        frame_path = state / 'frame.json'
        master, slave = pty.openpty()
        before_modes = termios.tcgetattr(slave)
        def resize(width, height):
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', height, width, 0, 0))
        resize(120, 40)
        process = subprocess.Popen([sys.executable, '-u', __file__, '--worker', '--root', str(root),
                                    '--state', str(state), '--output', str(frame_path)],
                                   stdin=slave, stdout=slave, stderr=slave,
                                   env=dict(os.environ, TERM='xterm-256color', PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1'),
                                   start_new_session=True)
        frame, tail = {}, b''
        def drain():
            nonlocal frame, tail
            ready, _, _ = select.select([master], [], [], .03)
            if ready:
                tail = (tail + os.read(master, 65536))[-65536:]
            if frame_path.exists():
                frame = json.loads(frame_path.read_text())
        def step(label, keys, predicate):
            before = frame.get('frame', 0)
            if keys:
                os.write(master, keys)
            deadline = time.monotonic() + 3
            while process.poll() is None and time.monotonic() < deadline:
                drain()
                if frame.get('frame', 0) > before and predicate(frame):
                    assert 'SIMULATED DATA' in frame['rows'][0]
                    report['witnesses'].append({'step': label, **frame})
                    return
            raise AssertionError((label, frame))
        def mouse(code, x, y, release=False):
            return f'\x1b[<{code};{x+1};{y+1}{"m" if release else "M"}'.encode()
        def drag(label):
            hit = frame['handles'][0]
            x, y = hit['x'], hit['y']
            step(label + ' press', mouse(0, x, y), lambda f: f['drag'] == 'recent_card')
            step(label + ' preview', mouse(32, x, y+2), lambda f: f['rows_override'].get('demo:cpu_temp') == 3)
            return x, y+2
        try:
            step('initial cards', b'', lambda f: bool(f['handles']))
            point = drag('settings interruption')
            step('open settings cancels preview', b'\x1bOR', lambda f: f['overlay'] == 'settings' and f['drag'] is None and not f['rows_override'])
            step('motion inside modal stays harmless', mouse(32, point[0], point[1]+2), lambda f: f['overlay'] == 'settings' and not f['rows_override'])
            step('close settings', b'\x1b', lambda f: f['overlay'] is None)
            point = drag('watch save')
            (state / 'trigger-sample').write_text('trigger')
            step('fresh watch event saves during preview', b'', lambda f: f['events'] == 1 and f['drag'] == 'recent_card')
            saved = json.loads((state / 'config.json').read_text())
            assert not saved['history_chart_rows'] and len(saved['events']) == 1
            step('focus out cancels preview', b'\x1b[O', lambda f: f['drag'] is None and not f['rows_override'])
            step('focus returns', b'\x1b[I', lambda f: f['drag'] is None)
            point = drag('terminal resize')
            resize(40, 10)
            step('compact terminal cancels old coordinates', b'', lambda f: f['size'] == [40,10] and f['drag'] is None and not f['rows_override'])
            step('late release does not commit cancelled drag', mouse(0, *point, release=True), lambda f: not f['rows_override'])
            resize(120, 40)
            step('restore full terminal', b'', lambda f: f['size'] == [120,40] and bool(f['handles']))
            point = drag('ordinary resize')
            step('release commits geometry', mouse(0, *point, release=True), lambda f: f['drag'] is None and f['rows_override'].get('demo:cpu_temp') == 3)
            saved = json.loads((state / 'config.json').read_text())
            assert saved['history_chart_rows']['demo:cpu_temp'] == 3 and len(saved['events']) == 1
            os.write(master, b'q')
            deadline = time.monotonic() + 3
            while process.poll() is None and time.monotonic() < deadline:
                drain()
            assert process.wait(1) == 0
            assert termios.tcgetattr(slave) == before_modes
            assert b'Traceback' not in tail
            report.update(result='pass', exit_code=0, terminal_restored=True,
                          scope='Short synthetic POSIX PTY SGR mouse/focus/physical-resize witness, not native Windows or live HWiNFO qualification.')
            current_hashes = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                              for p in sorted((root / 'src/hwinfo_term').glob('*.py'))}
            if current_hashes != module_hashes:
                raise RuntimeError('Source changed during qualification')
            output.parent.mkdir(parents=True, exist_ok=True)
            write(output, report)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            os.close(master)
            os.close(slave)
    print(json.dumps({'result': report['result'], 'steps': len(report['witnesses'])}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT, help='Source checkout to qualify; defaults to this checkout')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--state', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        raise SystemExit(worker(args.root, args.state, args.output))
    if os.name != 'posix':
        parser.error('this qualification requires a POSIX pseudo-terminal')
    qualify(args.root, args.output)
