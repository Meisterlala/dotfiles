#!/usr/bin/python3
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path.home() / 'source/MySuperWhisper'))
from remote_control import hold_key


def set_mute(index, muted):
    try:
        subprocess.run(['pactl', 'set-sink-input-mute', str(index), str(int(muted))],
                       check=True, timeout=1)
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        print(f'Discord playback {index}: {exc}', file=sys.stderr)
        return False


def main():
    muted = []
    try:
        try:
            streams = json.loads(subprocess.check_output(
                ['pactl', '-f', 'json', 'list', 'sink-inputs'], timeout=1))
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            print(f'Cannot check Discord playback: {exc}', file=sys.stderr)
            streams = []
        for stream in streams:
            if stream['properties'].get('application.name') == 'Discord' and not stream['mute']:
                if set_mute(stream['index'], True):
                    muted.append(stream['index'])
        hold_key()
    finally:
        for index in muted:
            set_mute(index, False)


if __name__ == '__main__':
    main()
