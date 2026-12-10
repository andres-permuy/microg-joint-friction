"""Pi-only offline timing comparison of a saved event stream. Run from the repo root."""
import argparse
import gc
import json
import resource
import tempfile
import time
from pathlib import Path
from experiment_scripts.motor_commissioning_v3 import Journal


def replay(source, mode):
    collections = []
    def record(phase, info):
        if phase == 'start':
            collections.append([time.monotonic_ns(), info['generation']])
        else:
            collections[-1].append(time.monotonic_ns())

    retained = []
    worst = (0, '')
    count = 0
    with tempfile.TemporaryDirectory() as directory:
        journal = Journal(Path(directory)/'scratch')
        gc.collect()
        enabled = gc.isenabled()
        gc.callbacks.append(record)
        if mode == 'deferred':
            gc.disable()
        try:
            for _ in range(3):
                with source.open() as stream:
                    for line in stream:
                        start = time.monotonic_ns()
                        row = json.loads(line)
                        kind = row.pop('kind')
                        row.pop('host_ns', None)
                        if kind in ('frame', 'combined_frame'):
                            retained.append(row)
                        journal.log(kind, **row)
                        worst = max(worst, (time.monotonic_ns()-start, kind))
                        count += 1
                        if kind == 'combined_frame':
                            time.sleep(.006)
        finally:
            gc.callbacks.remove(record)
            if enabled:
                gc.enable()
            journal.f.close()
    return dict(source=str(source), mode=mode, replayed_events=count,
                retained_records=len(retained), max_event_processing_ns=worst[0], worst_event=worst[1],
                slowest_journal_event=journal.slowest_log, collections=len(collections),
                longest_collection_ns=max((end-start for start, _, end in collections), default=0),
                peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('mode', choices=('normal', 'deferred'))
    args = parser.parse_args()
    print(json.dumps(replay(args.source, args.mode), indent=2))
