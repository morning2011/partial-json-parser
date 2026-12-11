from typing import TYPE_CHECKING, Tuple, Union

from .exceptions import MalformedJSON, PartialJSON
from .options import *

if TYPE_CHECKING:
    from typing import Literal

CompleteResult = Union[Tuple[int, Union[str, "Literal[True]"]], "Literal[False]"]  # (length, complete_string / already completed) / partial


def fix(json_string: str, allow_partial: Union[Allow, int] = ALL):
    """get the original slice and the trailing suffix separately"""

    return _fix(json_string, Allow(allow_partial), True)


def _fix(json_string: str, allow: Allow, is_top_level=False):
    try:
        # Only strip leading blanks for inspection: trailing blanks may be the content of an
        # unfinished string, and only the leading offset is needed to map positions back.
        start = len(json_string) - len(json_string.lstrip())
        result = complete_any(json_string.lstrip(), allow, is_top_level)
        if result is False:
            raise PartialJSON

        index, completion = result
        end = start + index

        if is_top_level and completion is True and not json_string[end:].strip():
            # The whole top-level value was consumed (only blanks remain). Keep the input as-is
            # so leading/trailing whitespace is preserved and both completion paths agree.
            return json_string, ""

        return json_string[:end], ("" if completion is True else completion)

    except (AssertionError, IndexError) as err:
        raise MalformedJSON(*err.args) from err


def skip_blank(text: str, index: int):
    try:
        while text[index].isspace():
            index += 1
    except IndexError:
        pass
    return index


def complete_any(json_string: str, allow: Allow, is_top_level=False) -> CompleteResult:
    i = skip_blank(json_string, 0)
    char = json_string[i]

    if char == '"':
        return complete_str(json_string, allow)

    if char in "1234567890":
        return complete_num(json_string.rstrip(), allow, is_top_level)

    if char == "[":
        return complete_arr(json_string, allow)

    if char == "{":
        return complete_obj(json_string, allow)

    # Trailing blanks are not part of a literal, so they can be ignored while recovering it.
    json_string = json_string.rstrip()

    if json_string.startswith("null"):
        return (4, True)
    if "null".startswith(json_string):
        return (0, "null") if NULL in allow else False

    if json_string.startswith("true"):
        return (4, True)
    if "true".startswith(json_string):
        return (0, "true") if BOOL in allow else False

    if json_string.startswith("false"):
        return (5, True)
    if "false".startswith(json_string):
        return (0, "false") if BOOL in allow else False

    if json_string.startswith("Infinity"):
        return (8, True)
    if "Infinity".startswith(json_string):
        return (0, "Infinity") if INFINITY in allow else False

    if char == "-":
        if len(json_string) == 1:
            return False
        elif json_string[1] != "I":
            return complete_num(json_string, allow, is_top_level)

    if json_string.startswith("-Infinity"):
        return (9, True)
    if "-Infinity".startswith(json_string):
        return (0, "-Infinity") if _INFINITY in allow else False

    if json_string.startswith("NaN"):
        return (3, True)
    if "NaN".startswith(json_string):
        return (0, "NaN") if NAN in allow else False

    raise MalformedJSON(f"Unexpected character {char}")


def safe_string_end(json_string: str, end: int) -> int:
    """Return the largest cut ``<= end`` whose retained content is valid UTF-8 text.

    An incomplete string may be cut right after an unpaired surrogate, either as a raw code
    point or as an escaped ``\\uD800``-``\\uDFFF``.  Decoding such a snapshot yields a lone
    surrogate that cannot be encoded as UTF-8, and the next chunk would replace it with the
    decoded pair, i.e. the delivered content would roll back.  Cutting before the lone
    surrogate keeps every snapshot both UTF-8 encodable and a correct prefix of the final
    value; the code point is exposed once its counterpart has arrived.
    """

    is_high = lambda code: 0xD800 <= code <= 0xDBFF
    is_low = lambda code: 0xDC00 <= code <= 0xDFFF

    def hex4(start: int):
        digits = json_string[start : start + 4]
        if len(digits) == 4 and all(char in "0123456789abcdefABCDEF" for char in digits):
            return int(digits, 16)
        return None

    i = 1
    while i < end:
        char = json_string[i]

        if "\ud800" <= char <= "\udfff":
            # A raw surrogate code point can never be part of UTF-8 text, so stop before it.
            return i

        if char == "\\" and i + 1 < end and json_string[i + 1] == "u" and i + 6 <= end:
            code = hex4(i + 2)
            if code is not None:
                if is_high(code):
                    # A high surrogate is only safe once its encoded low counterpart is present.
                    if i + 12 <= end and json_string[i + 6 : i + 8] == "\\u":
                        low = hex4(i + 8)
                        if low is not None and is_low(low):
                            i += 12
                            continue
                    return i
                if is_low(code):  # a low surrogate without a preceding high one
                    return i
                i += 6
                continue

        i += 2 if char == "\\" else 1

    return end


def complete_str(json_string: str, allow: Allow) -> CompleteResult:
    assert json_string[0] == '"'

    length = len(json_string)

    i = 1

    try:
        while True:
            char = json_string[i]

            if char == "\\":
                if i + 1 == length:
                    raise IndexError
                i += 2
                continue
            if char == '"':
                return i + 1, True

            i += 1

    except IndexError:
        if STR not in allow:
            return False

        def not_escaped(index: int):
            text_before = json_string[:index]
            count = index - len(text_before.rstrip("\\"))
            return count % 2 == 0

        # Trailing blanks can be part of the unfinished string, but a dangling backslash or a
        # raw control character cannot, so they delimit the content that may be kept.
        trimmed_end = len(json_string.rstrip())
        escape_end = min(i, trimmed_end)
        if escape_end and json_string[escape_end - 1] == "\\" and not_escaped(escape_end - 1):
            escape_end -= 1
            i = escape_end
        elif any(ord(char) < 32 for char in json_string[trimmed_end:]):
            i = trimmed_end

        # \uXXXX
        _u = json_string.rfind("\\u", max(0, escape_end - 5), escape_end)
        if _u != -1 and not_escaped(_u):
            return safe_string_end(json_string, _u), '"'

        # \UXXXXXXXX
        _U = json_string.rfind("\\U", max(0, escape_end - 9), escape_end)
        if _U != -1 and not_escaped(_U):
            return safe_string_end(json_string, _U), '"'

        # \xXX
        _x = json_string.rfind("\\x", max(0, escape_end - 3), escape_end)
        if _x != -1 and not_escaped(_x):
            return safe_string_end(json_string, _x), '"'

        return safe_string_end(json_string, i), '"'


def complete_arr(json_string: str, allow: Allow) -> CompleteResult:
    assert json_string[0] == "["
    i = j = 1

    try:
        while True:
            j = skip_blank(json_string, j)

            if json_string[j] == "]":
                return j + 1, True

            result = complete_any(json_string[j:], allow)

            if result is False:  # incomplete
                return (i, "]") if ARR in allow else False
            if result[1] is True:  # complete
                i = j = j + result[0]
            else:  # incomplete
                return (j + result[0], result[1] + "]") if ARR in allow else False

            j = skip_blank(json_string, j)

            if json_string[j] == ",":
                j += 1
            elif json_string[j] == "]":
                return j + 1, True
            else:
                raise MalformedJSON(f"Expected ',' or ']', got {json_string[j]}")
    except IndexError:
        return (i, "]") if ARR in allow else False


def complete_obj(json_string: str, allow: Allow) -> CompleteResult:
    assert json_string[0] == "{"
    i = j = 1

    try:
        while True:
            j = skip_blank(json_string, j)

            if json_string[j] == "}":
                return j + 1, True

            result = complete_str(json_string[j:], allow)
            if result and result[1] is True:  # complete
                j += result[0]
            else:  # incomplete
                return (i, "}") if OBJ in allow else False

            j = skip_blank(json_string, j)

            if json_string[j] != ":":
                raise MalformedJSON(f"Expected ':', got {json_string[j]}")
            j += 1

            j = skip_blank(json_string, j)

            result = complete_any(json_string[j:], allow)
            if result is False:  # incomplete
                return (i, "}") if OBJ in allow else False
            if result[1] is True:  # complete
                i = j = j + result[0]
            else:  # incomplete
                return (j + result[0], result[1] + "}") if OBJ in allow else False

            j = skip_blank(json_string, j)

            if json_string[j] == ",":
                j += 1
            elif json_string[j] == "}":
                return j + 1, True
            else:
                raise MalformedJSON(f"Expected ',' or '}}', got {json_string[j]}")
    except IndexError:
        return (i, "}") if OBJ in allow else False


def complete_num(json_string: str, allow: Allow, is_top_level=False) -> CompleteResult:
    i = 1
    length = len(json_string)

    # forward
    while i < length and json_string[i] in "1234567890.-+eE":
        i += 1

    modified = False

    # backward
    while json_string[i - 1] in ".-+eE":
        modified = True
        i -= 1

    if modified or i == length and not is_top_level:
        return (i, "") if NUM in allow else False
    else:
        return i, True
