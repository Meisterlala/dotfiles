#!/usr/bin/python3
"""Turn a case-button press into a wake event while Hypridle blanks the displays."""

import logging
import os
import shlex
import signal
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path
from select import select

logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')

# A terminal can inherit systemd's environment, but not its original process ID.
if __name__ == '__main__' and os.getenv('SYSTEMD_EXEC_PID') != str(os.getpid()):
    logging.error(
        'Run as a systemd user service:\n'
        'systemd-run --user --collect --unit hypr-wake-button %s\n'
        'To stop it: systemctl --user stop hypr-wake-button.service',
        shlex.quote(str(Path(__file__).absolute())),
    )
    raise SystemExit(1)

try:
    from evdev import InputDevice, UInput
    from evdev.ecodes import EV_KEY, KEY_POWER, KEY_WAKEUP
except ModuleNotFoundError as error:
    if error.name != 'evdev':
        raise
    logging.error('Missing python-evdev: cannot capture the power button. Leaving displays on.')
    raise SystemExit(1) from None


def grab_power_buttons(resources: ExitStack) -> list[InputDevice]:
    buttons = []
    for node in Path('/sys/class/input').glob('event*'):
        if (node / 'device/name').read_text().strip() != 'Power Button':
            continue

        device = InputDevice(f'/dev/input/{node.name}')
        resources.callback(device.close)  # Closing releases the exclusive grab.

        # Never grab a keyboard just because it has a power key.
        keys = set(device.capabilities().get(EV_KEY, []))
        only_power_keys = keys and keys.issubset({KEY_POWER, KEY_WAKEUP})
        if device.name != 'Power Button' or not only_power_keys:
            raise RuntimeError(f'Unexpected power button: {device.path}')

        device.grab()
        logging.info('Captured power button %s', device.path)
        buttons.append(device)

    if not buttons:
        raise RuntimeError('No case power button found')
    return buttons


def wait_for_press(buttons: list[InputDevice]) -> None:
    while True:
        readable, _, _ = select(buttons, [], [])
        for button in readable:
            if any(event.type == EV_KEY and event.value == 1 for event in button.read()):
                logging.info('Press on %s; sending KEY_WAKEUP', button.path)
                return


def send_wake(wake: UInput) -> None:
    for value in (1, 0):  # Press, then release.
        wake.write(EV_KEY, KEY_WAKEUP, value)
        wake.syn()


def set_displays(state: str) -> None:
    command = f'hl.dsp.dpms({{ state = "{state}" }})'
    logging.info('Setting DPMS %s', state)
    result = subprocess.run(['hyprctl', 'dispatch', command], check=state == 'off')
    if result.returncode:
        logging.error('Failed to restore displays (hyprctl exit %d)', result.returncode)


def main() -> None:
    with ExitStack() as resources:
        buttons = grab_power_buttons(resources)
        wake = resources.enter_context(UInput({EV_KEY: [KEY_WAKEUP]}, name='Hypridle Wake'))

        try:
            set_displays('off')
            wait_for_press(buttons)
            send_wake(wake)
            # Hypridle normally stops us immediately. Fall back if it doesn't.
            time.sleep(2)
            logging.warning('No stop request within 2s of wake; restoring displays directly')
        finally:
            set_displays('on')
            # Keep the wake press away from logind until the button is released.
            while any(button.active_keys() for button in buttons):
                time.sleep(0.01)


def on_resume(signum, frame):
    raise SystemExit  # Run main's cleanup even when another device woke the PC.


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, on_resume)
    try:
        main()
    finally:
        logging.info('Power-button capture ended')
