#!/usr/bin/env python3
"""Select and run one parabola; backup slots always require a primary pass."""
import argparse
import importlib
import importlib.metadata
import os
import re
import json
from pathlib import Path
import sys


def use_checkout_python():
    """Keep an ordinary python3 invocation in the environment created by setup."""
    venv = Path(__file__).resolve().parent / '.venv'
    if venv.is_dir() and Path(sys.prefix).resolve() != venv.resolve():
        python = venv / 'bin' / 'python'
        if not os.access(python, os.X_OK):
            raise SystemExit('Checkout environment is incomplete. Run ./setup_roboclaw.sh.')
        os.execv(str(python), [str(python), str(Path(__file__).resolve()), *sys.argv[1:]])


def script(number):
    return importlib.import_module(f'parabolas.p{number:02d}')


class Session:
    def __init__(self, args):
        self.args = args
        self.primary = args.slot

    def repeat_primary(self):
        choices = tuple(range(1,13)) if self.args.slot == 13 else (*range(1,13), *range(14,18))
        label = '1–12' if self.args.slot == 13 else '1–12 or 14–17'
        if self.args.repeat is None:
            answer = input(f'Pass to repeat ({label}), or Enter to leave backup unused: ').strip()
            if not answer:
                return 0
            original = int(answer)
        else:
            original = self.args.repeat
        if original not in choices:
            raise ValueError(f'Select a repeat from {label}')
        self.primary = original
        return script(original).run(self)

    def coast(self, angle):
        return self.acquire(angle, 'coast')

    def onset(self, angle):
        return self.acquire(angle, 'encoder-onset-v1')

    def acquire(self, angle, kind):
        args = self.args
        description = 'nominal 500 RPM coast' if kind == 'coast' else 'one forward onset ramp, fine PWM steps from 0.025% to 3%'
        print(f'Pass {args.slot:02d}, primary {self.primary:02d}: {angle}° latch, {description}, one 20 s window.')
        if args.replay:
            from acquisition.results import publish
            result, summary = publish(args.replay, args.slot, self.primary, angle)
            print(f'Model results: {result}')
            print(json.dumps(summary, indent=2))
            return 0 if summary.get('usable_window') else 1
        if not args.ground and not args.reduced_g:
            print('Plan preview. Use --ground for a powered rehearsal or --reduced-g with the approved --max-g.')
            return 0
        if not sys.stdin.isatty():
            raise ValueError('Powered capture requires an attended interactive terminal')
        if args.reduced_g and (args.max_g is None or not 0 < args.max_g < 1):
            raise ValueError('Enter the team-selected specific-force ceiling with --max-g for reduced-g acquisition')
        from basicmicro import Basicmicro  # Resolve the SDK before the operator arms anything.
        from acquisition.capture import capture
        if importlib.metadata.version('basicmicro') != '2.0.10':
            raise ValueError('Expected BasicMicro 2.0.10. Run ./setup_roboclaw.sh.')
        mode = 'ground' if args.ground else 'reduced-g'
        destination = args.output / mode / f'pass_{args.slot:02d}'
        if destination.exists():
            manifest_path = destination / 'capture' / 'manifest.json'
            previous = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}
            if not (args.ground and previous.get('outcome') == 'complete' and previous.get('fault_latched') is False
                    and previous.get('final_idle_verified') is True):
                raise ValueError(f'Pass {args.slot} is reserved at {destination}. Review the prior attempt before selecting a backup.')
            print(f'Completed ground pass exists at {destination}. Its data will be preserved.')
            series = input('Separate ground rehearsal series name, or Enter to cancel: ').strip()
            if not series:
                return 1
            if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}',series):
                raise ValueError('Use letters, digits, underscores or hyphens for the series name')
            args.output = args.output/'series'/series
            if (args.output/mode/destination.name).exists():
                raise ValueError('This series already contains that pass')
            print(f'Ground series: {args.output}. Use --output with this path for its other passes.')
        print('Confirm authorization for this one pass, stationary wheel, correct secured latch, closed guard, '
              'encoder connected, independent stop within reach and sole use of both USB devices. '
              'Acquire the stationary fixture reference at 1 g. Any earlier fault requires review.')
        operator = input('Operator name (Enter to cancel): ').strip()
        if not operator or input(f'Type READY {args.slot} {angle} to proceed: ').strip() != f'READY {args.slot} {angle}':
            print('Cancelled before opening hardware.')
            return 1
        return capture(args.slot, self.primary, angle, args.output, args.max_g, operator, kind=kind)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--slot', type=int, choices=range(1,21))
    parser.add_argument('--repeat', type=int, choices=(*range(1,13), *range(14,18)), help='Scheduled pass for a backup slot')
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parent/'recordings')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--preview', action='store_true', help='Show the selected pass without starting acquisition')
    modes.add_argument('--ground', action='store_true', help='Supervised powered 1 g rehearsal')
    modes.add_argument('--reduced-g', action='store_true', help='Supervised acquisition with operator cue and specific-force criterion')
    modes.add_argument('--replay', type=Path, metavar='CAPTURE', help='Offline replay of one combined recording directory')
    parser.add_argument('--max-g', type=float, help='Team-approved magnitude ceiling in g for the reduced-g phase')
    args = parser.parse_args(argv)
    if args.max_g is not None and not args.reduced_g:
        parser.error('--max-g applies only to --reduced-g')
    try:
        interactive_menu = args.slot is None and sys.stdin.isatty()
        if args.slot is None:
            for index in range(1,21):
                print(f'{index:2}  {script(index).__doc__}')
            answer = input('Which parabola (1–20), or Enter to exit? ').strip()
            if not answer:
                return 0
            args.slot = int(answer)
        # Earlier recordings used slots 13–20 solely as coast backups. Replay their captured identity.
        if args.replay:
            manifest = json.loads((args.replay/'manifest.json').read_text())
            if 'slot' in manifest:
                primary = manifest['primary']
                if args.slot != manifest['slot'] or args.repeat not in (None,primary):
                    raise ValueError('Recorded slot/primary differs from selection')
                expected = 'encoder-onset-v1' if primary in range(14,18) else 'coast'
                if primary not in (*range(1,13),*range(14,18)) or manifest.get('experiment_kind','coast') != expected:
                    raise ValueError('Invalid recorded primary or experiment kind')
                session = Session(args)
                session.primary = primary
                return script(primary).run(session)
        if args.slot not in range(1,21) or (args.repeat is not None and args.slot not in (13,18,19,20)):
            raise ValueError('Choose a pass 1–20; only backup slots take --repeat')
        if interactive_menu and not (args.preview or args.ground or args.reduced_g or args.replay):
            choice = input('Mode: [Enter] preview, G ground rehearsal, R reduced-g acquisition: ').strip().upper()
            if choice not in ('','G','R'):
                raise ValueError('Unknown acquisition mode')
            args.ground, args.reduced_g = choice == 'G', choice == 'R'
            if args.reduced_g:
                args.max_g = float(input('Team-approved specific-force ceiling in g: '))
        return script(args.slot).run(Session(args))
    except (EOFError, KeyboardInterrupt):
        print('Interrupted. Verify physical standstill if a capture was active.', file=sys.stderr)
        return 1
    except (ModuleNotFoundError, importlib.metadata.PackageNotFoundError) as exc:
        print(f'Missing runtime dependency ({exc}). Run ./setup_roboclaw.sh from the checkout root.', file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    use_checkout_python()
    raise SystemExit(main())
