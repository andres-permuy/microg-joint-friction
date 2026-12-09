"""Generate synthetic model-comparison outputs or replay historical coastdowns."""

import argparse
from datetime import datetime, timezone
from itertools import groupby
import json
from pathlib import Path
from uuid import uuid4

from src.config_loader import load_config
from src.model_report import compare_models, write_tables, write_svg
from src.tests.replay_trajectory import replay_file
from src.tests.test_stribeck import nonlinear_positions


def main() -> None:
    """Export report evidence without accessing hardware or asserting passivity."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files',nargs='*',type=Path)
    args = parser.parse_args()
    hw,ctrl,analysis,cal = (load_config(n) for n in ('hardware','control','analysis','calibration'))
    output=Path(__file__).resolve().parents[2]/'results'/f'phase8a4_report_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}_{uuid4().hex[:8]}'
    output.mkdir(parents=True)
    entries=[]
    def record(label,points,audit=None):
        report=compare_models(points,analysis,cal)
        name=f'trial_{len(entries)+1:02d}'
        if report['positions']:
            folder=output/name
            write_tables(report,folder)
            write_svg(report,folder/'comparison.svg',label)
        summary={k:v for k,v in report.items() if k not in ('positions','derivatives','curve')}
        entries.append({'label':label,'directory':name if report['positions'] else None,
                        'audit':audit,**summary})
        print(f'{label}: {report["status"]} | {report["preference"] or report["reason"]}')
        if report['stribeck']:
            print(f'  Position RMSE: {report["baseline"]["position_rmse_rad"]:.6g} -> {report["stribeck"]["position_rmse_rad"]:.6g} rad')
    if not args.files:
        record('SYNTHETIC — quantized Stribeck trajectory',nonlinear_positions(True))
    else:
        for path in args.files:
            candidates=[]
            audits,_=replay_file(path,hw,ctrl,analysis,position_segments=candidates)
            by_audit={id(a):p for a,p in candidates}
            for audit in audits:
                label=f'{path.name} stage {audit["stage_id"]}'
                points=by_audit.get(id(audit),[])
                if not points:
                    entries.append({'label':label,'audit':audit,'status':'excluded',
                                    'reason':'No eligible coast candidate positions'})
                    print(f'{label}: excluded | No eligible coast candidate positions')
                for segment,group in groupby(points,key=lambda p:p.segment):
                    record(f'{label} segment {segment}',list(group),audit)
    manifest={'source':'historical' if args.files else 'synthetic',
              'physical_passivity_verified':False,'analysis':analysis,'calibration':cal,'hardware':hw,
              'entries':entries,'note':'Descriptive screening only. No statistical confidence intervals or certified friction coefficients.'}
    (output/'manifest.json').write_text(json.dumps(manifest,indent=2,allow_nan=False)+'\n')
    print(f'Results: {output}')


if __name__=='__main__':
    main()
