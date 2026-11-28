"""Physical inputs: EC11 knob (volume, push = mute) and the Choc key (play/pause, hold = next).

Optional: without gpiozero or GPIO hardware (a laptop), the app runs touch-only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from .state import Command, MuteToggle, Next, Toggle, VolumeStep

log = logging.getLogger(__name__)

ENCODER_A, ENCODER_B = 17, 27
KNOB_SWITCH = 22
PLAY_KEY = 23
BUTTON_BOUNCE_S = 0.025
LONG_PRESS_S = 0.8


def start_inputs(loop: asyncio.AbstractEventLoop, submit: Callable[[Command], None]) -> list[Any] | None:
    """Returns the devices (keep a reference so they stay open), or None without GPIO."""
    try:
        from gpiozero import Button, RotaryEncoder
    except ImportError as e:
        log.info("GPIO inputs off (gpiozero not importable: %s)", e)
        return None

    def send(cmd: Command) -> None:
        # gpiozero calls back from its own threads.
        loop.call_soon_threadsafe(submit, cmd)

    try:
        factory = None
        try:
            from gpiozero.pins.lgpio import LGPIOFactory

            factory = LGPIOFactory()
        except Exception as e:  # lgpio missing or no gpiochip: let gpiozero pick
            log.info("lgpio pin factory unavailable (%s); using gpiozero's default", e)

        # max_steps=0: count forever, no clamping. gpiozero's state machine fires one
        # step per full quadrature cycle, which is one detent on a 20/20 EC11.
        knob = RotaryEncoder(ENCODER_A, ENCODER_B, max_steps=0, pin_factory=factory)
        knob.when_rotated_clockwise = lambda: send(VolumeStep(1))
        knob.when_rotated_counter_clockwise = lambda: send(VolumeStep(-1))

        knob_switch = Button(KNOB_SWITCH, pull_up=True, bounce_time=BUTTON_BOUNCE_S, pin_factory=factory)
        knob_switch.when_pressed = lambda: send(MuteToggle())

        key = Button(
            PLAY_KEY, pull_up=True, bounce_time=BUTTON_BOUNCE_S, hold_time=LONG_PRESS_S, pin_factory=factory
        )
        held = False

        def on_press() -> None:
            nonlocal held
            held = False

        def on_hold() -> None:
            nonlocal held
            held = True
            send(Next())

        def on_release() -> None:
            if not held:
                send(Toggle())

        key.when_pressed = on_press
        key.when_held = on_hold
        key.when_released = on_release
    except Exception as e:
        log.info("GPIO inputs off (%s: %s)", type(e).__name__, e)
        return None

    log.info("GPIO inputs on: knob %d/%d, mute %d, key %d", ENCODER_A, ENCODER_B, KNOB_SWITCH, PLAY_KEY)
    return [knob, knob_switch, key]
