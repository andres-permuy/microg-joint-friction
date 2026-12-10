"""Publish a self-contained, repeatable model bundle after a pass is archived."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from acquisition.review import review_samples
from acquisition.storage import sync_directory
from src.model_report import compare_models, write_svg, write_tables
from src.trajectory import EncoderObservation, reconstruct


RESULTS = Path(__file__).resolve().parents[1] / 'model_results'
VERSION = 'window-coast-1'


def checksum(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def dump(path, obj):
    path.write_text(json.dumps(obj, indent=2, allow_nan=False)+'\n')


def checked_result(dest):
    hashes = json.loads((dest/'checksums.json').read_text())
    for name, expected in hashes.items():
        if Path(name).name != name or checksum(dest/name) != expected:
            raise ValueError(f'Published result checksum mismatch: {dest/name}')
    return json.loads((dest/'window.json').read_text())


def publish(directory, slot, primary, angle, *, root=None):
    source = Path(directory)
    manifest = json.loads((source/'manifest.json').read_text())
    if manifest.get('operator_orientation_deg') != angle:
        raise ValueError('Recording latch differs from selected pass')
    if ('slot' in manifest and (manifest['slot'],manifest.get('primary')) != (slot,primary)):
        raise ValueError('Recorded slot/primary differs from selection')
    mode = manifest.get('mode') if 'slot' in manifest else 'historical-ground'
    if mode not in ('ground','reduced-g','historical-ground'):
        raise ValueError('Unknown recorded mode')
    files = ['manifest.json']
    if (source/'combined.csv').is_file():
        files.append('combined.csv')
    elif manifest.get('outcome') == 'complete':
        raise ValueError('Completed pass is missing combined.csv')
    hashes = {name:checksum(source/name) for name in files}
    archive = source.parent/'archive_sha256.json'
    if archive.is_file() and source.name == 'capture':
        expected = json.loads(archive.read_text())
        if any(h != expected.get('capture/'+name) for name,h in hashes.items()):
            raise ValueError('Archived capture checksum mismatch')
    is_onset = manifest.get('experiment_kind') == 'encoder-onset-v1'
    version = 'encoder-onset-v1' if is_onset else VERSION
    key = hashlib.sha256(json.dumps([version, slot, primary, angle, hashes], sort_keys=True).encode()).hexdigest()[:16]
    parent = (RESULTS if root is None else Path(root))/mode
    parent.mkdir(exist_ok=True, parents=True)
    dest = parent/f'pass_{slot:02d}_{key}'
    if dest.exists():
        return dest, checked_result(dest)
    temp = Path(tempfile.mkdtemp(prefix='.pending-', dir=parent))
    try:
        for name, digest in hashes.items():
            shutil.copyfile(source/name, temp/name)
            if checksum(temp/name) != digest:
                raise OSError(f'Capture changed while publishing {name}')
        model = dict(status='excluded', preference=None, baseline=None, stribeck=None)
        if manifest.get('outcome') != 'complete' or manifest.get('fault_latched') is not False or manifest.get('final_idle_verified') is not True:
            reason = f"Capture {manifest.get('outcome')}: {manifest.get('reason')}; final idle = {manifest.get('final_idle_verified')}"
            window = dict(usable_window=False, reason=reason)
            model['reason'] = reason
        elif is_onset:
            from acquisition.onset import review
            window = review(temp, manifest)
            model.update(status=window.get('status','excluded'), reason=window.get('reason'))
        else:
            try:
                window, selected, m = review_samples(temp, angle)
            except ValueError as exc:
                window = dict(usable_window=False, reason=str(exc))
            if window['usable_window']:
                cfg = m['source_configs']
                observations = [EncoderObservation(float(r['encoder_time_s']), int(r['encoder_count'])) for r in selected]
                points = reconstruct(observations, m['nominal_cpr'], cfg['analysis']['trajectory']['max_gap_s'])
                model = compare_models(points, cfg['analysis'], cfg['calibration'])
                write_tables(model, temp)
                if model['positions']:
                    write_svg(model, temp/'model.svg', f'Pass {slot:02d} | {angle}° | {mode} | {model["preference"]}')
                for name in ('positions','derivatives','curve'):
                    del model[name]
            else:
                model['reason'] = window.get('reason', 'Plateau or contiguous in-window coast did not meet the recorded analysis criteria')
        model.update(method=version, slot=slot, primary=primary, angle_deg=angle, mode=mode,
                     source_sha256=hashes)
        if is_onset:
            model.update(experiment_kind=version, onset=window, breakaway_torque_mNm=None,
                         scope='Applied PWM at first persistent forward encoder motion.')
        else:
            model.update(equation='-dω/dt = c + excess exp(-(ω/ws)^2) + b ω (forward motion)',
                         scope='Single-pass net retarding loss. Torque scaling uses provisional inertia; electrical passivity and static breakaway are unverified.')
        dump(temp/'model.json', model)
        dump(temp/'window.json', window)
        dump(temp/'checksums.json', {p.name:checksum(p) for p in sorted(temp.iterdir())})
        for p in temp.iterdir():
            with p.open('rb') as f:
                os.fsync(f.fileno())
        sync_directory(temp)
        try:
            temp.rename(dest)
        except OSError:
            if not dest.is_dir():
                raise
            return dest, checked_result(dest)
        sync_directory(parent)
        return dest, window
    finally:
        if temp.exists():
            shutil.rmtree(temp)
