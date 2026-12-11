class KitError(Exception):
    """A problem the user can fix; printed without a traceback."""


class NeedsUser(KitError):
    """The command must run as another OS user: root (user="") or a kit user such as the gatekeeper. `kit` prints the
    exact `sudo ...` command that reruns it."""

    def __init__(self, why: str, user: str = ""):
        super().__init__(why)
        self.why = why
        self.user = user
