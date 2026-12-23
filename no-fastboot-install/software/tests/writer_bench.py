"""Shared offline bench for the USB writer host protocol.

Drives the real ``run_protocol`` with inert, protocol-correct camera replies and
no libusb: ``run_protocol`` and ``decode`` are extracted by AST so none of the
frozen/import machinery runs. Used by both the fault-injection test and the
dry-run/confirm-gate test so there is exactly one camera double.
"""
from datetime import datetime, timezone
from pathlib import Path
import ast
import json
import struct
import sys
import time

SOFTWARE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOFTWARE / 'app'))
from diagnostics import describe, secondary
from state_io import claim_once

FORMAT = struct.Struct('<8s16s15q32s32s')
FIELDS = ('version', 'phase', 'error', 'euid', 'pid', 'ppid', 'loader_pid', 'cleanup', 'mode',
          'rows', 'write_calls', 'write_bytes', 'rollback', 'flags', 'io_status')
NONCE = '11' * 16
MISSING_STATUS = 268435462


def require(value, message):
    if not value:
        raise ValueError(message)


def save_json(path, value):
    Path(path).write_text(json.dumps(value), 'utf-8')


def publication(phase, **extra):
    """A protocol-correct native publication (ready=2, prepared=3, result=6)."""
    values = dict(version=1, phase=phase, error=0, euid=0, pid=101, ppid=1, loader_pid=50, cleanup=0,
                  mode=1, rows=1, write_calls=1 if phase == 6 else 0, write_bytes=4 if phase == 6 else 0,
                  rollback=0, flags={2: 3, 3: 31, 6: 255}[phase], io_status=0)
    values.update(extra)
    before = values.pop('before', 'aa' * 32)
    after = values.pop('after', 'bb' * 32)
    nonce = values.pop('nonce', NONCE)
    return FORMAT.pack(b'M4P1WR01', bytes.fromhex(nonce), *(values[k] for k in FIELDS),
                       bytes.fromhex(before), bytes.fromhex(after))


def load_protocol(meta):
    """Return the real ``run_protocol`` wired to a fixture ``meta`` with no imports."""
    env = dict(Path=Path, datetime=datetime, timezone=timezone, time=time, struct=struct, json=json,
               require=require, save_json=save_json, claim_once=claim_once, RESULT=FORMAT, FIELDS=FIELDS,
               MODE={'apply': 1}, LAUNCH=struct.Struct('<8s16s10q'), validate=lambda _: meta, local_path=Path,
               token=lambda meta, commit=False: b'COMMIT' if commit else b'PREPARE', MISSING_STATUS=MISSING_STATUS,
               describe=describe, secondary=secondary)
    for name, names in [('receiver_stock/receiver_writer_job.py', {'decode'}),
                        ('workflow/receiver_usb_writer_user.py', {'ProtocolError', 'poll_publication', 'run_protocol'})]:
        path = SOFTWARE / 'app' / name
        tree = ast.parse(path.read_text('utf-8'))
        selected = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in names]
        exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), 'exec'), env)
    return env['run_protocol']


def single_window_meta():
    """The one-window ``apply`` fixture shared by the bench tests."""
    return dict(nonce=NONCE, direction='apply', job_dir='/fixture', source_sha256='aa' * 32,
                target_sha256='bb' * 32, windows=[dict(name='w0000', length=4)], patch_set='fixture',
                goal='fixture', target_gate_state='fixture', origin_gate_state='fixture',
                target_version_gate_kind='fixture')


def build_job(root):
    """Lay down a minimal writer job (inert worker + one 8-byte window) under ``root``."""
    job = root / 'job'
    job.mkdir()
    (job / 'assets').mkdir()
    (job / 'libJit.so').write_bytes(b'inert')
    (job / 'assets/table').write_bytes(b'table')
    (job / 'assets/w0000').write_bytes(b'OLD!NEW!')
    return job


def happy_path_data():
    """The published files a healthy camera returns for the single-window fixture."""
    return dict(ready=publication(2), prepared=publication(3), result=publication(6), rb0000=b'NEW!',
                launch=struct.pack('<8s16s10q', b'M4BOOT01', bytes.fromhex(NONCE), 1, 3, 0, 0, 50, 0, 101, 101, 0, 0))


def make_session(data, calls):
    """A bench camera: serves ``data`` by selected name, logs writes into ``calls``,
    and lands staged table/window packets (minus the 3-byte Jiritsu prefix) so readback matches."""
    class Missing(Exception):
        status = MISSING_STATUS

    class Session:
        def _select(self, path):
            self.name = path.rsplit('/', 1)[-1]

        def _read_selected(self, size):
            if self.name not in data:
                raise Missing()
            return data[self.name]

        def _jiritsu(self, cmd, value):
            calls.append(self.name)
            if self.name in ('table', 'w0000'):
                data[self.name] = value[3:]
            return b''

    return Session()
