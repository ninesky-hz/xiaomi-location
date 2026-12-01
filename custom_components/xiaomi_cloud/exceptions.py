from __future__ import annotations


class XiaomiCloudError(Exception):
    pass


class ConfigError(XiaomiCloudError):
    pass


class AuthError(ConfigError):
    pass


class TemporaryError(XiaomiCloudError):
    pass


class EmptyDataError(TemporaryError):
    pass

