"""The token syntax of target column templates, shared by `ws.targets` (rendering) and `ws.config`
(validation). It imports nothing from `ws`, so either can import it without a cycle."""

import re

TOKEN = re.compile(r"\{\{|\}\}|\{([^{}]*)\}")


def placeholders(template: str) -> list:
    """The field names a template uses, in order; `{{` and `}}` are literal braces and give none."""
    return [m.group(1).partition(":")[0].strip() for m in TOKEN.finditer(template) if m.group(1) is not None]
