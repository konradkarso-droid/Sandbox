"""Read-only NVML selection and thermal stop. Never use an ordinal supplied by the caller."""
from contextlib import contextmanager
import ctypes as c
import re

RTX = "NVIDIA GeForce RTX 3060"
IDENTITY = re.compile(r"GPU-[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")


def select(cards):
    matches = [(uid, handle) for name, uid, handle in cards if name == RTX]
    if len(matches) != 1 or not IDENTITY.fullmatch(matches[0][0]):
        raise RuntimeError("CARD")
    return matches[0]


def thermal(flags, temperature, slowdown):
    # NVML SW_THERMAL_SLOWDOWN and HW_THERMAL_SLOWDOWN. Optional readings.
    if flags & (0x20 | 0x40) or (temperature is not None and slowdown is not None and temperature >= slowdown):
        raise RuntimeError("HEAT")


@contextmanager
def device():
    # LOAD_LIBRARY_SEARCH_SYSTEM32, never load a copy from PATH or the working directory.
    try:
        lib = c.WinDLL("nvml.dll", winmode=0x800)
        if lib.nvmlInit_v2():
            raise RuntimeError("DRIVER")
    except (OSError, AttributeError) as e:
        raise RuntimeError("DRIVER") from e
    try:
        total = c.c_uint()
        if lib.nvmlDeviceGetCount_v2(c.byref(total)) or not 1 <= total.value <= 32:
            raise RuntimeError("CARD")
        cards = []
        for index in range(total.value):
            handle = c.c_void_p()
            name, uid = c.create_string_buffer(128), c.create_string_buffer(96)
            if (lib.nvmlDeviceGetHandleByIndex_v2(index, c.byref(handle))
                    or lib.nvmlDeviceGetName(handle, name, len(name))
                    or lib.nvmlDeviceGetUUID(handle, uid, len(uid))):
                raise RuntimeError("CARD")
            cards.append((name.value.decode("ascii"), uid.value.decode("ascii"), handle))
        uuid, card = select(cards)

        def reading(symbol, value, *args):
            call = getattr(lib, symbol, None)
            if call is None:
                return None
            result = call(card, *args, c.byref(value))
            if result == 0:
                return value.value
            if result in (3, 4):  # NOT_SUPPORTED, NO_PERMISSION
                return None
            raise RuntimeError("DRIVER")

        def check():
            flags = reading("nvmlDeviceGetCurrentClocksThrottleReasons", c.c_ulonglong())
            temperature = reading("nvmlDeviceGetTemperature", c.c_uint(), 0)
            limit = reading("nvmlDeviceGetTemperatureThreshold", c.c_uint(), 1)
            thermal(flags or 0, temperature, limit)

        check()
        yield uuid, check
    finally:
        lib.nvmlShutdown()
