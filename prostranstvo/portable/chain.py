"""Value-only arithmetic. No code, paths, flags or host permissions on the wire."""
import json


def integer(x):
    return type(x) is int and -(2**31) <= x < 2**31


def decode(raw):
    if not isinstance(raw, bytes) or len(raw) > 1024:
        raise ValueError("size")
    data = json.loads(raw.decode("ascii"))
    if type(data) is list and len(data) == 3 and data[0] == "STOCK1":
        _, initial, moves = data
        if (not integer(initial) or initial < 0 or type(moves) is not list
                or not 1 <= len(moves) <= 16
                or not all(integer(x) and 0 < abs(x) <= 2147483647 for x in moves)):
            raise ValueError("stock")
        return data
    if type(data) is list and len(data) == 3 and data[0] in ("CALC1", "CALC2"):
        validate_calculator(data[1], data[2], repeat=data[0] == "CALC2")
        return data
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


def validate_calculator(formula, rows, *, repeat=False):
    """Фиксированное дерево. CALC2 допускает ровно один второй вход той же величины."""
    if type(formula) is not str or len(formula) not in ((7, 9) if repeat else (5, 7)):
        raise ValueError("formula")
    size = (len(formula) + 1) // 2 - int(repeat)
    letters = "abcd"[:size]
    remaining = set(letters)
    bounds = []
    for symbol in formula:
        if symbol in letters:
            if symbol in remaining:
                remaining.remove(symbol)
            elif repeat:
                repeat = False
            else:
                raise ValueError("repeated input")
            bounds.append(100)
        elif symbol in "+-*" and len(bounds) >= 2:
            right, left = bounds.pop(), bounds.pop()
            # Проверяем каждую ветвь на всём диапазоне до запуска.
            limit = left * right if symbol == "*" else left + right
            if not integer(limit):
                raise ValueError("overflow")
            bounds.append(limit)
        else:
            raise ValueError("symbol")
    if len(bounds) != 1 or remaining or repeat:
        raise ValueError("tree")
    if type(rows) is not list or not 1 <= len(rows) <= 16:
        raise ValueError("rows")
    seen = set()
    for row in rows:
        if (type(row) is not list or len(row) != size
                or not all(type(x) is int and -100 <= x <= 100 for x in row)
                or tuple(row) in seen):
            raise ValueError("row")
        seen.add(tuple(row))


def calculate(formula, row):
    stack = []
    for symbol in formula:
        if symbol in "abcd":
            stack.append(row[ord(symbol) - ord("a")])
        else:
            right, left = stack.pop(), stack.pop()
            if symbol == "+":
                result = left + right
            elif symbol == "-":
                result = left - right
            elif symbol == "*":
                result = left * right
            else:
                raise ValueError("operator")
            stack.append(result)
    return stack[0]


def apply(order):
    if order[0] == "STOCK1":
        _, balance, moves = order
        values = []
        for amount in moves:
            if balance + amount < 0:
                values.append(-1)  # отказ, прежний остаток сохраняется
            else:
                balance += amount
                if not integer(balance):
                    raise ValueError("stock overflow")
                values.append(balance)
        return values
    if order[0] in ("CALC1", "CALC2"):
        return [calculate(order[1], row) for row in order[2]]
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
