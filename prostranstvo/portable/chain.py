"""One value-only Forge IntChain. No code, paths, flags or host permissions on the wire."""
import json


def integer(x):
    return type(x) is int and -(2**31) <= x < 2**31


def decode(raw):
    if not isinstance(raw, bytes) or len(raw) > 1024:
        raise ValueError("size")
    data = json.loads(raw.decode("ascii"))
    if (type(data) is not list or len(data) != 3 or data[0] != "INT1"
            or not integer(data[1]) or type(data[2]) is not list or not 1 <= len(data[2]) <= 4):
        raise ValueError("order")
    for step in data[2]:
        if (type(step) is not list or len(step) not in (2, 3)
                or step[0] not in ("ADD", "SUBTRACT", "MULTIPLY", "CLAMP")
                or not all(type(n) is int and -999 <= n <= 999 for n in step[1:])
                or (len(step) == 3) != (step[0] == "CLAMP")
                or len(step) == 3 and step[1] >= step[2]):
            raise ValueError("step")
    return data


def apply(order):
    _, x, steps = order
    for op, n, *high in steps:
        if op == "ADD":
            x += n
        elif op == "SUBTRACT":
            x -= n
        elif op == "MULTIPLY":
            x *= n
        elif op == "CLAMP":
            x = max(n, min(x, high[0]))
        else:
            raise ValueError("unknown step")
        # Same signed 32-bit wrap at each operation as Kotlin Int, including before CLAMP.
        x = (x + 2**31) % 2**32 - 2**31
    return x
