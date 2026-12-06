"""Synthesize speech as a PCM WAV using the host Flite library."""

import ctypes
from threading import Lock

_voice_lock = Lock()


def synthesize(text, path):
    # Flite's voice registry is process-wide.
    with _voice_lock:
        flite = ctypes.CDLL("libflite.so.1")
        voices = ctypes.CDLL("libflite_cmu_us_kal.so.1")
        voices.register_cmu_us_kal.argtypes = [ctypes.c_char_p]
        voices.register_cmu_us_kal.restype = ctypes.c_void_p
        voices.unregister_cmu_us_kal.argtypes = [ctypes.c_void_p]
        voices.unregister_cmu_us_kal.restype = None
        flite.flite_text_to_speech.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_char_p]
        flite.flite_text_to_speech.restype = ctypes.c_float
        flite.flite_init()
        voice = voices.register_cmu_us_kal(None)
        if not voice:
            raise RuntimeError("could not initialize Flite voice")
        try:
            flite.flite_text_to_speech(text.encode(), voice, bytes(path))
        finally:
            voices.unregister_cmu_us_kal(voice)

