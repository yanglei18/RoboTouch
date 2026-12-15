"""Minimal dependency check before an explicitly requested native launch."""

import importlib.util
import platform


class LiveExecutionUnavailableError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def check_native_dependencies() -> None:
    if platform.system() != "Linux":
        raise LiveExecutionUnavailableError(
            "live_univtac_requires_linux",
            "live UniVTAC execution requires Linux; CPU fake evidence is not substituted",
        )
    try:
        isaac_spec = importlib.util.find_spec("isaaclab.app")
    except (ImportError, AttributeError) as error:
        raise LiveExecutionUnavailableError(
            "isaaclab_app_unavailable", "isaaclab.app dependency preflight failed"
        ) from error
    if isaac_spec is None:
        raise LiveExecutionUnavailableError(
            "isaaclab_app_unavailable", "isaaclab.app is unavailable"
        )
