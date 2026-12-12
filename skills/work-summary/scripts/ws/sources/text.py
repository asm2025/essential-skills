"""Text helpers shared by the readers that turn comments and reviews into items."""

DETAIL_LIMIT = 200


def one_line(text, limit: int = DETAIL_LIMIT) -> str:
    """The text on one line (whitespace collapsed), cut to `limit` characters with an ellipsis."""
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def comment_detail(path: str | None, body: str | None) -> str:
    """`comment: <path>: <body>`, leaving out the parts that are empty (never trimming the text)."""
    parts = ["comment"]
    if path:
        parts.append(path)
    text = one_line(body)
    if text:
        parts.append(text)
    return ": ".join(parts)
