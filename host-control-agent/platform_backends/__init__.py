"""Platform backend auto-detection and factory."""

import platform

from .base import PlatformBackend


def get_platform_backend() -> PlatformBackend:
    """Return the correct backend for the current OS."""
    system = platform.system().lower()
    if system == "windows":
        from .windows_backend import WindowsBackend
        return WindowsBackend()
    if system == "darwin":
        from .macos_backend import MacOSBackend
        return MacOSBackend()
    # Default to Linux for any other Unix-like system
    from .linux_backend import LinuxBackend
    return LinuxBackend()


__all__ = ["PlatformBackend", "get_platform_backend"]
