"""One pydantic schema for each parameter shape the app's routes declare, built once per process.

``build_app`` registers about a thousand routes, and FastAPI gives every parameter and every response of
them a pydantic ``TypeAdapter``, whose schema it generates from scratch. Nearly all of those are the same
few shapes (a ``str`` query parameter, a path id, the same request model), so the app took about a second
to build and over a third of that was generating schemas that already existed. Hundreds of tests build
the app, and together they spent a third of the suite on it.

A ``TypeAdapter`` holds nothing but the compiled schema of its type, and FastAPI only validates and
serialises through it, so two parameters whose annotation and field description print the same can share
one. The key is that description rather than the field object, which is new for every route; anything
whose description names an object by address (a function, an instance) simply never matches. Where
FastAPI's internals no longer look like this, nothing is replaced and the suite is only slower.
"""

from __future__ import annotations

from typing import Any


def share_type_adapters() -> object | None:
    """Make FastAPI reuse a ``TypeAdapter`` for an annotation it has already built one for.

    Returns what to give back to :func:`restore`, or ``None`` when there was nothing to replace.
    """
    try:
        from fastapi._compat import v2
    except ImportError:
        return None
    real = getattr(v2, "TypeAdapter", None)
    if real is None:
        return None
    built: dict[Any, Any] = {}

    def type_adapter(annotated: Any, *args: Any, **kwargs: Any) -> Any:
        metadata = getattr(annotated, "__metadata__", None)
        # FastAPI makes a new ``Body_*`` model class for every route that takes a form or a file: that
        # one never matches again, and holding on to it would keep every app the suite builds alive.
        if metadata is None or args or getattr(annotated.__origin__, "__name__", "").startswith("Body_"):
            return real(annotated, *args, **kwargs)
        try:
            key = (annotated.__origin__, tuple(repr(item) for item in metadata), tuple(sorted((name, repr(value)) for name, value in kwargs.items())))
            known = built.get(key)
        except TypeError:  # an annotation that cannot be hashed is built each time, as before
            return real(annotated, *args, **kwargs)
        if known is None:
            known = built[key] = real(annotated, *args, **kwargs)
        return known

    v2.TypeAdapter = type_adapter
    return v2, real


def restore(shared: object | None) -> None:
    if shared is not None:
        module, real = shared  # type: ignore[misc]
        module.TypeAdapter = real
