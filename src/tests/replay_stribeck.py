"""Assess historical Stribeck eligibility and retain conditional inertia scaling."""

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
from itertools import groupby
import json
from pathlib import Path
from uuid import uuid4

from src.config_loader import load_config
from src.friction import total_inertia
from src.stribeck import fit_stribeck
from src.tests.replay_trajectory import replay_file


def main() -> None:
    """Replay historical segments without claiming physical friction calibration."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files",nargs="+",type=Path)
    args = parser.parse_args()
    hardware,control,analysis,calibration = (load_config(n) for n in
                                             ("hardware","control","analysis","calibration"))
    inertia = total_inertia(calibration,analysis)
    reports = []
    for path in args.files:
        candidates = []
        audits,curves = replay_file(path,hardware,control,analysis,position_segments=candidates)
        by_audit = {id(a):p for a,p in candidates}
        for audit in audits:
            record = {"trajectory_audit":audit,"position_fits":[],"passive_coast_verified":False,
                      "historical_assembly_inertia_verified":False}
            for seg,group in groupby(by_audit.get(id(audit),[]),key=lambda p:p.segment):
                points = list(group)
                result = {"segment":seg,"samples":len(points),
                          "duration_s":points[-1].time_s-points[0].time_s}
                try:
                    result.update(outcome="exploratory",fit=asdict(fit_stribeck(points,analysis,calibration)))
                except ValueError as exc:
                    result.update(outcome="excluded",reason=str(exc))
                record["position_fits"].append(result)
            if not record["position_fits"]:
                record["reason"] = "No eligible coast candidate positions"
            selected = [r for r in curves if r["stage_id"] == audit["stage_id"] and
                        r["above_speed_floor"] and r["time_s"] >= audit["first_release_row_s"] and
                        r["time_s"] <= audit["first_release_row_s"]+audit["audit"]["audited_duration_s"]]
            record["conditional_retarding_torque_nm_range"] = (
                [min(r["negative_alpha_rad_s2"] for r in selected)*inertia,
                 max(r["negative_alpha_rad_s2"] for r in selected)*inertia]
                if selected and inertia is not None else None)
            reports.append(record)
    output = Path(__file__).resolve().parents[2]/"results"/(
        f'phase8a3_stribeck_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}_{uuid4().hex[:8]}')
    output.mkdir(parents=True)
    data = {"method":"fixed p=2 integrated moving Stribeck position model; historical row timestamps; exploratory only",
            "inertia_note":"Alex external assembly estimate plus nominal rotor; historical assembly unverified",
            "total_inertia_kg_m2":inertia,"analysis":analysis,"calibration":calibration,
            "hardware":hardware,"control":control,"intervals":reports}
    (output/"manifest.json").write_text(json.dumps(data,indent=2,allow_nan=False)+"\n")
    print(f"Results: {output}")
    print(f"Estimated total inertia: {inertia} kg m^2")
    for r in reports:
        a=r["trajectory_audit"]
        reasons = [s.get("reason",s["outcome"]) for s in r["position_fits"]]
        print(f'{a["source_file"]} stage {a["stage_id"]}: {"; ".join(reasons) or r.get("reason")}')
        if r["conditional_retarding_torque_nm_range"] is not None:
            lo,hi = r["conditional_retarding_torque_nm_range"]
            print(f'  Conditional net retarding torque: {lo*1000:.3f}–{hi*1000:.3f} mNm')
    print("Historical assembly and electrical passivity unverified. No certified friction coefficients.")


if __name__ == "__main__":
    main()
