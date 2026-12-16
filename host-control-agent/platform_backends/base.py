"""Abstract base class for platform-specific host-control backends."""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple
import subprocess


class PlatformBackend(ABC):
    """Interface that each OS-specific backend must implement."""

    @property
    @abstractmethod
    def platform_name(self) -> str:
        """Return 'windows', 'macos', or 'linux'."""

    # --- Window management ---------------------------------------------------

    @abstractmethod
    def list_windows(
        self, process_filter: str = "", title_filter: str = ""
    ) -> List[Dict[str, Any]]:
        """Return visible windows as dicts with pid, process, title, window_handle."""

    @abstractmethod
    def focus_window(
        self,
        pid: Optional[int],
        title: str,
        process_name: str,
        window_handle: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Bring a window to the foreground. Return info dict."""

    @abstractmethod
    def get_foreground_window(self) -> Dict[str, Any]:
        """Return a dict describing the currently active window."""

    @abstractmethod
    def get_window_bounds(self, window_handle: int) -> Dict[str, Any]:
        """Return position/size dict for the given window handle."""

    # --- App / target discovery ----------------------------------------------

    @abstractmethod
    def discover_launch_targets(
        self, query: str = "", limit: int = 24
    ) -> List[Dict[str, Any]]:
        """Find launchable apps/processes matching *query*."""

    @abstractmethod
    def resolve_app_launch_command(
        self, app_id: str, args: List[str], cwd: Optional[str]
    ) -> Tuple[List[str], Optional[Any], str]:
        """Return (argv, working_dir, resolved_app_id) for launching an app."""

    @abstractmethod
    def app_launch_popen_kwargs(self) -> Dict[str, Any]:
        """Extra kwargs for subprocess.Popen when launching apps."""

    # --- Script / shell execution --------------------------------------------

    @abstractmethod
    def run_script(
        self,
        script: str,
        language: str = "auto",
        timeout_seconds: float = 30.0,
        cwd: Optional[str] = None,
    ) -> subprocess.CompletedProcess:
        """Execute an inline script in the requested language."""

    @abstractmethod
    def get_native_shell(self) -> str:
        """Return the default scripting language name, e.g. 'powershell' or 'bash'."""

    # --- Notification --------------------------------------------------------

    @abstractmethod
    def send_notification(self, title: str, body: str) -> Dict[str, Any]:
        """Show a desktop notification. Return result dict."""
