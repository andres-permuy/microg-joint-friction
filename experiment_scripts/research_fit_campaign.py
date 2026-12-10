"""Offline-only reanalysis of a research checkpoint; no motor or sensor access.
Preserves captured files/checkpoint and uses the captured configuration.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4
from experiment_scripts.research_trial import digest
from experiment_scripts.research_campaign import summarize_trial, add, save
from experiment_scripts.combined_commissioning_v2 import offline_analysis

def locate(record, data_root):
    original=Path(record['directory'])
    if original.is_dir(): return original
    parts=original.parts
    if len(parts)<3 or not parts[-3].startswith('research_campaign_') or not parts[-2].startswith('angle_') or not parts[-1].startswith('combined_commissioning_'):
        raise ValueError('Cannot relocate '+str(original))
    path=Path(data_root).joinpath(*parts[-3:])
    if not path.is_dir(): raise FileNotFoundError(path)
    return path

def fit_campaign(checkpoint, output, data_root=None):
    checkpoint=Path(checkpoint);old=json.loads((checkpoint/'campaign.json').read_text());plan=old['plan']
    if digest(plan)!=old['plan_sha256']: raise ValueError('Checkpoint plan hash mismatch')
    data_root=Path(data_root) if data_root is not None else checkpoint.parent
    # Verify all capture hashes and configuration/plan provenance before fitting.
    work=[]
    for r in old['trials']:
        path=locate(r,data_root);p=next(x for x in plan['points'] if x['id']==r['point_id'])
        if hashlib.sha256((path/'combined.csv').read_bytes()).hexdigest()!=r['source_sha256']: raise ValueError('Capture hash mismatch '+str(path))
        row=summarize_trial(path,plan,r['orientation_deg'],p)
        if row['config_sha256']!=r['config_sha256']: raise ValueError('Capture config mismatch '+str(path))
        work.append((path,p,r))
    rows=[]
    for path,p,r in work:
        print('Fitting',path,flush=True)
        # offline_analysis uses the configuration snapshot from the manifest.
        m=json.loads((path/'manifest.json').read_text())
        if not m.get('source_configs'): raise ValueError('Missing captured config '+str(path))
        offline_analysis(path,m['source_configs'])
        add(rows,summarize_trial(path,plan,r['orientation_deg'],p))
    dest=Path(output)/('research_offline_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid4().hex[:8]);dest.mkdir(parents=True)
    save(dest,plan,rows,old.get('attempts',[]),'offline_complete')
    return dest

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('checkpoint',type=Path);p.add_argument('--output',type=Path,default=Path('results'));p.add_argument('--data-root',type=Path)
    a=p.parse_args();print('Offline output:',fit_campaign(a.checkpoint,a.output,a.data_root))
    return 0

if __name__=='__main__':raise SystemExit(main())
