"""Built-in resource names used by SDK drivers and profile bindings.

A profile's inventory contains the resources used by its configured capabilities.
Additional drivers can supply their own resource names.
"""

# Portable roles supplied by robot body adapters.
BODY_MOTION = "body.motion"
BODY_LIGHT = "body.light"

LAMP_MOTION = "lamp.motion"
LAMP_LED = "lamp.led"
CAMERA_RGB = "camera.rgb"
AUDIO_INPUT = "audio.input"
AUDIO_OUTPUT = "audio.output"
