"""Run ON the Pi with the backend stopped (it owns the pins): prints every knob and key event.

    sudo systemctl stop lyricpi && python3 input_test.py 90; sudo systemctl start lyricpi
"""

import sys
import time

from gpiozero import Button, RotaryEncoder

from lyricpi.inputs import BUTTON_BOUNCE_S, ENCODER_A, ENCODER_B, KNOB_SWITCH, PLAY_KEY

t0 = time.monotonic()


def say(what: str) -> None:
    print(f"{time.monotonic() - t0:6.2f}s  {what}", flush=True)


knob = RotaryEncoder(ENCODER_A, ENCODER_B, max_steps=0)
knob.when_rotated_clockwise = lambda: say(f"knob +1 (clockwise)      total {knob.steps:+d}")
knob.when_rotated_counter_clockwise = lambda: say(f"knob -1 (anticlockwise)  total {knob.steps:+d}")
push = Button(KNOB_SWITCH, bounce_time=BUTTON_BOUNCE_S)
push.when_pressed = lambda: say("knob pressed")
push.when_released = lambda: say("knob released")
key = Button(PLAY_KEY, bounce_time=BUTTON_BOUNCE_S)
key.when_pressed = lambda: say("key pressed")
key.when_released = lambda: say("key released")

# A pin that reads pressed with nothing touched means a wire to GND in the wrong place.
say(f"at rest: knob push {'PRESSED?' if push.is_pressed else 'ok'}, key {'PRESSED?' if key.is_pressed else 'ok'}")
say(f"listening for {sys.argv[1] if len(sys.argv) > 1 else 60} s: turn the knob slowly, press it, press the key")
time.sleep(float(sys.argv[1]) if len(sys.argv) > 1 else 60)
say("done")
