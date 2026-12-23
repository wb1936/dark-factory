"""Run the unmodified kickoff CLI on Windows. Only the Linux pytest path uses /.

From the kickoff checkout: python -X utf8 ../windows_harness.py run ...
"""
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch


def docker_args(args):
    if isinstance(args, list) and args[:2] == ['docker', 'run'] and 'df-harness-runner' in args:
        i = args.index('df-harness-runner') + 1
        if args[i:i+3] == ['python', '-m', 'pytest'] and len(args) > i+3:
            target = args[i+3]
            if target.startswith('challenges\\'):
                return [*args[:i+3], target.replace('\\', '/'), *args[i+4:]]
    return args


if __name__ == '__main__':
    sys.path.insert(0, str(Path.cwd()))
    from harness.cli import main

    run = subprocess.run

    def windows_run(args, *pos, **kwargs):
        return run(docker_args(args), *pos, **kwargs)

    with patch.object(subprocess, 'run', windows_run):
        raise SystemExit(main())
