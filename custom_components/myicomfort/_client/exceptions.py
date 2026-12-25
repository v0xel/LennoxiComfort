"""Failures never include request URLs, identities or response bodies."""


class ClientError(Exception):
    """Base for cloud and validation failures."""


class InvalidCredentials(ClientError):
    """Authentication failed."""


class SelectionError(ClientError):
    """No unambiguous target."""


class Unavailable(ClientError):
    """Transient read failure."""


class RateLimited(Unavailable):
    """Account cooldown in effect."""


class Malformed(ClientError):
    """Invalid response."""


class MissingPayload(Malformed):
    """The endpoint returned no usable document or an empty list."""


class Rejected(ClientError):
    """The server refused this operation."""


class Uncertain(ClientError):
    """A write may have reached the server. Do not replay."""
