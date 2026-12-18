"""dev-kit 2.0: one gate between coding agents and main."""
CAPABILITIES = ("follows-only-certified-pins",)
try:
    from kit._version import VERSION
except ImportError:
    VERSION = "dev"
