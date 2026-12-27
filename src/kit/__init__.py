"""dev-kit 2.0: one gate between coding agents and main."""
CAPABILITIES = ("follows-only-certified-pins", "runner merge-ready")
try:
    from kit._version import VERSION
except ImportError:
    VERSION = "dev"
