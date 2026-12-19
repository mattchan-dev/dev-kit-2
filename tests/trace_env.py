"""How a test builds a child environment that picked tests still trace; no side effects, so fakes run as programs import it."""
import os
from typing import Dict, Tuple

TRACE_VARIABLES = ("KIT_TRACE_DIR", "KIT_TRACE_TEST")


def outer_env(drop: Tuple[str, ...] = ("KIT_",)) -> Dict[str, str]:
    """This run's environment without the variables that start with `drop`, but with the picked-tests trace variables, so
    a kit or Python a test starts is traced like the test itself."""
    return {k: v for k, v in os.environ.items() if not k.startswith(drop) or k in TRACE_VARIABLES}


def trace_variables() -> Dict[str, str]:
    """Only the picked-tests trace variables of this run, for an environment built from scratch."""
    return {k: v for k, v in os.environ.items() if k in TRACE_VARIABLES}


def python_path(*first: str) -> str:
    """A PYTHONPATH of `first`, then, while picked tests trace this run, this run's own entries, which hold the trace hook."""
    outer = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p] if os.environ.get("KIT_TRACE_DIR") else []
    return os.pathsep.join(list(first) + outer)
