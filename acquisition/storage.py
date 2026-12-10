"""Durable, checksum-verified archive of a RAM recording."""
import os
import shutil
import hashlib
import json


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def archive_staged_trial(staged, destination):
    # Called only after the trial child exits. Keep the RAM copy on any error.
    pending = destination/'archive.pending'
    shutil.copytree(staged, pending)
    digests = {}
    for path in sorted(staged.rglob('*')):
        if path.is_file():
            relative = path.relative_to(staged)
            with path.open('rb') as source, (pending/relative).open('rb') as archived:
                checksum = hashlib.file_digest(source, 'sha256').hexdigest()
                if hashlib.file_digest(archived, 'sha256').hexdigest() != checksum:
                    raise OSError(f'Archive checksum mismatch for {relative}. RAM source: {staged}')
                os.fsync(archived.fileno())
            digests[str(relative)] = checksum
    for directory in sorted((d for d in pending.rglob('*') if d.is_dir()), reverse=True):
        sync_directory(directory)
    for item in pending.iterdir():
        target = destination/item.name
        if target.exists():
            raise FileExistsError(target)
        item.rename(target)
    pending.rmdir()
    with (destination/'archive_sha256.json').open('x') as file:
        json.dump(digests,file,indent=2)
        file.flush()
        os.fsync(file.fileno())
    sync_directory(destination)
    shutil.rmtree(staged)
