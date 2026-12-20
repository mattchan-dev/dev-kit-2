"""Copied out as `sitecustomize` next to kit_trace: starts the trace hook, then loads any real sitecustomize."""
import os
import sys

if __name__ == "sitecustomize":
    if os.environ.get("KIT_TRACE_DIR"):
        try:
            import kit_trace
            kit_trace.start()
        except Exception:
            pass

    _here = os.path.dirname(os.path.abspath(__file__))
    _saved = sys.path[:]
    _this = sys.modules.pop("sitecustomize", None)
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != _here]
    try:
        import sitecustomize
    except ImportError:
        if _this is not None:
            sys.modules["sitecustomize"] = _this
    finally:
        sys.path[:] = _saved
