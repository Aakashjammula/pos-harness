"""Keeps big packages out of memory until something uses them.

pos shares its machine with the model it talks to, so what an idle server
holds matters. Two things were loaded at start that most runs never touch:
numpy (only voice and read aloud need it) and the Anthropic and Google SDKs
(deepagents imports both, whatever provider is in use).
"""

from __future__ import annotations

import importlib
import sys
import threading
import time
from collections.abc import Callable
from types import ModuleType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np
else:

    class _LazyModule:
        """Stands in for a module and imports it at the first attribute read."""

        def __init__(self, name: str) -> None:
            self._name = name

        def __getattr__(self, attr: str) -> Any:
            value = getattr(importlib.import_module(self._name), attr)
            setattr(self, attr, value)  # later reads skip __getattr__
            return value

    np = _LazyModule("numpy")


# -- deepagents without every provider's SDK -------------------------------

# What deepagents imports at module level from packages pos may never need.
_PROVIDER_CLASSES = {
    "langchain_anthropic": ("ChatAnthropic",),
    "langchain_anthropic.middleware": ("AnthropicPromptCachingMiddleware",),
    "langchain_google_genai": ("ChatGoogleGenerativeAI",),
}


class _ProviderClass(type):
    """A placeholder for a class in a package that isn't loaded yet.

    deepagents uses these for `isinstance(model, ChatAnthropic)` and to build
    one; both give the same answer as with the real class. An instance can
    only exist once the real package is loaded, so until then the answer to
    isinstance is simply no.
    """

    _module: str

    def __new__(mcls, name: str, bases: tuple[type, ...], ns: dict[str, Any]) -> _ProviderClass:
        if bases:  # a placeholder can't be a base class: load the real package
            raise ImportError(f"{bases[0].__name__} is needed to define {name}")
        return super().__new__(mcls, name, bases, ns)

    def __instancecheck__(cls, obj: object) -> bool:
        real = getattr(sys.modules.get(cls._module), cls.__name__, None)
        return real is not None and isinstance(obj, real)

    def __call__(cls, *args: Any, **kwargs: Any) -> Any:
        return getattr(importlib.import_module(cls._module), cls.__name__)(*args, **kwargs)


def import_deepagents() -> None:
    """Imports deepagents without loading the Anthropic and Google SDKs.

    Placeholders answer for the two packages while deepagents loads, and are
    then taken away: choosing a Claude or Gemini model imports the real ones.
    Call before anything imports deepagents. If a newer deepagents wants
    something the placeholders lack, it is imported the ordinary way.
    """
    if "deepagents" in sys.modules:
        return
    stubs: dict[str, ModuleType] = {}
    if not any(name in sys.modules for name in _PROVIDER_CLASSES):
        for name, classes in _PROVIDER_CLASSES.items():
            stub = ModuleType(name)
            for cls in classes:
                setattr(stub, cls, _ProviderClass(cls, (), {"_module": name, "__module__": name}))
            stubs[name] = stub
    sys.modules.update(stubs)
    try:
        importlib.import_module("deepagents")
    except ImportError:
        if not stubs:
            raise
    finally:
        for name, stub in stubs.items():
            if sys.modules.get(name) is stub:
                del sys.modules[name]
    importlib.import_module("deepagents")


# -- unloading what hasn't been used for a while ---------------------------


class IdleUnload:
    """Calls `unload` once nothing has used a model for `seconds`.

    `lock` is the owner's re-entrant lock, held while the model is in use, so
    a model is never dropped in the middle of a clip.
    """

    def __init__(self, lock: Any, unload: Callable[[], None], seconds: Callable[[], float]) -> None:
        self._lock = lock
        self._unload = unload
        self._seconds = seconds
        self._last = 0.0
        self._holds = 0
        self._timer: threading.Timer | None = None

    def used(self) -> None:
        """Starts the wait again."""
        with self._lock:
            self._last = time.monotonic()
            if self._timer is None and not self._holds:
                self._arm(self._seconds())

    def hold(self) -> None:
        """Keeps the model until the matching `release` (a live stream)."""
        with self._lock:
            self._holds += 1

    def release(self) -> None:
        with self._lock:
            self._holds = max(0, self._holds - 1)
            self.used()

    def _arm(self, delay: float) -> None:
        if delay <= 0:  # 0 turns unloading off
            return
        self._timer = threading.Timer(delay, self._fire)
        self._timer.daemon = True
        self._timer.start()

    def _fire(self) -> None:
        import gc

        with self._lock:
            self._timer = None
            if self._holds:
                return  # release() starts the wait again
            left = self._last + self._seconds() - time.monotonic()
            if left > 0:
                self._arm(left)
                return
            self._unload()
        gc.collect()  # engines may hold their native session in a cycle
