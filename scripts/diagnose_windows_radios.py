"""Read-only diagnostics for Windows Bluetooth/radio API feasibility.

This module does not change radio state. It distinguishes PnP discovery from
Windows.Devices.Radios control prerequisites so a failed UI search is never
reported as proof that hardware is absent.
"""
from __future__ import annotations

import ctypes
import json
import os
import platform
import subprocess
import sys
from ctypes import wintypes
from typing import Any, Dict, List, Optional


ERROR_INSUFFICIENT_BUFFER = 122
APPMODEL_ERROR_NO_PACKAGE = 15700

_POWERSHELL_QUERY = r"""
$ErrorActionPreference = 'Stop'
$items = @(Get-PnpDevice -Class Bluetooth -PresentOnly -ErrorAction Stop |
    Select-Object Status, FriendlyName)
ConvertTo-Json -InputObject $items -Compress -Depth 3
"""


def query_package_identity() -> Dict[str, Any]:
    """Return whether this process has MSIX/AppX package identity (Windows only)."""
    if os.name != "nt":
        return {"status": "unsupported_platform", "package_full_name": None}

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_package_name = kernel32.GetCurrentPackageFullName
        get_package_name.argtypes = [
            ctypes.POINTER(wintypes.UINT),
            wintypes.LPWSTR,
        ]
        get_package_name.restype = wintypes.UINT

        length = wintypes.UINT(0)
        result = int(get_package_name(ctypes.byref(length), None))

        if result == APPMODEL_ERROR_NO_PACKAGE:
            return {"status": "unpackaged", "package_full_name": None}
        if result != ERROR_INSUFFICIENT_BUFFER or length.value == 0:
            return {
                "status": "probe_error",
                "package_full_name": None,
                "error_code": result,
            }

        buffer = ctypes.create_unicode_buffer(length.value)
        result = int(get_package_name(ctypes.byref(length), buffer))
        if result != 0:
            return {
                "status": "probe_error",
                "package_full_name": None,
                "error_code": result,
            }
        return {"status": "packaged", "package_full_name": buffer.value}
    except Exception as exc:
        return {
            "status": "probe_error",
            "package_full_name": None,
            "error": str(exc),
        }


def query_present_bluetooth_devices(
    powershell_executable: str = "powershell.exe",
    runner=subprocess.run,
) -> Dict[str, Any]:
    """Read present Bluetooth PnP devices via Get-PnpDevice; never mutates devices."""
    if os.name != "nt":
        return {"status": "unsupported_platform", "devices": []}

    try:
        completed = runner(
            [
                powershell_executable,
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                _POWERSHELL_QUERY,
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except Exception as exc:
        return {"status": "query_error", "devices": [], "error": str(exc)}

    if completed.returncode != 0:
        message = (completed.stderr or completed.stdout or "Get-PnpDevice failed").strip()
        return {
            "status": "query_error",
            "devices": [],
            "error": message,
            "return_code": completed.returncode,
        }

    output = (completed.stdout or "").strip()
    if not output:
        return {"status": "query_error", "devices": [], "error": "PowerShell returned no JSON output"}

    try:
        decoded = json.loads(output)
    except json.JSONDecodeError as exc:
        return {
            "status": "query_error",
            "devices": [],
            "error": f"Could not parse Get-PnpDevice JSON: {exc}",
        }

    if decoded is None:
        devices: List[Dict[str, Any]] = []
    elif isinstance(decoded, dict):
        devices = [decoded]
    elif isinstance(decoded, list):
        devices = [item for item in decoded if isinstance(item, dict)]
    else:
        return {
            "status": "query_error",
            "devices": [],
            "error": "Unexpected Get-PnpDevice JSON shape",
        }

    safe_devices = [
        {
            "status": str(item.get("Status") or "Unknown"),
            "friendly_name": str(item.get("FriendlyName") or "Unnamed Bluetooth device"),
        }
        for item in devices
    ]
    return {
        "status": "devices_found" if safe_devices else "no_present_devices_reported",
        "devices": safe_devices,
        "count": len(safe_devices),
    }


def build_diagnostic_report(
    package_identity: Dict[str, Any],
    bluetooth_devices: Dict[str, Any],
    *,
    os_name: Optional[str] = None,
    os_version: Optional[str] = None,
) -> Dict[str, Any]:
    """Combine independent probes without inferring missing hardware from UI failures."""
    current_os = os.name if os_name is None else os_name
    windows = current_os == "nt"

    package_status = package_identity.get("status", "unknown")
    if not windows:
        native_control = {
            "status": "unsupported_platform",
            "api": "Windows.Devices.Radios",
            "requires_manifest_capability": "radios",
            "explanation": "Windows radio APIs are available only on Windows.",
        }
    elif package_status == "unpackaged":
        native_control = {
            "status": "unpackaged_runtime_support_unverified",
            "api": "Windows.Devices.Radios",
            "requires_manifest_capability": "radios",
            "explanation": (
                "The current process has no MSIX/AppX package identity. Microsoft documents "
                "the 'radios' device capability for Windows.Devices.Radios. Whether this "
                "unpackaged PySide6 process can use the API under its Windows runtime and "
                "permission model has not been tested; do not assume support or impossibility."
            ),
        }
    elif package_status == "packaged":
        native_control = {
            "status": "package_capability_must_be_confirmed",
            "api": "Windows.Devices.Radios",
            "requires_manifest_capability": "radios",
            "explanation": (
                "Package identity is present, but the installed package manifest's "
                "'radios' device capability and runtime access have not been verified."
            ),
        }
    else:
        native_control = {
            "status": "unknown",
            "api": "Windows.Devices.Radios",
            "requires_manifest_capability": "radios",
            "explanation": "Package identity could not be established; native radio control readiness is unknown.",
        }

    pnp_status = bluetooth_devices.get("status", "unknown")
    if pnp_status == "no_present_devices_reported":
        pnp_interpretation = (
            "No present Bluetooth PnP devices were reported by Get-PnpDevice. "
            "This does not prove that the computer has no Bluetooth hardware; "
            "the adapter may be disabled, missing a driver, or unavailable to PnP."
        )
    elif pnp_status == "query_error":
        pnp_interpretation = "Bluetooth PnP discovery failed; hardware presence is unknown."
    elif pnp_status == "devices_found":
        pnp_interpretation = "Windows reported one or more present Bluetooth PnP devices."
    else:
        pnp_interpretation = "Bluetooth PnP discovery was not performed on this platform."

    return {
        "read_only": True,
        "platform": "Windows" if windows else platform.system() or current_os,
        "os_version": platform.platform() if os_version is None else os_version,
        "package_identity": package_identity,
        "bluetooth_pnp": {
            **bluetooth_devices,
            "interpretation": pnp_interpretation,
        },
        "native_radio_control": native_control,
        "important": (
            "A missing UI Automation control is not evidence that Bluetooth hardware "
            "or its driver is absent. This diagnostic performs no radio state changes. "
            "Microsoft documents the 'radios' device capability for Windows.Devices.Radios; "
            "unpackaged Python runtime compatibility requires a separate live probe."
        ),
    }


def diagnose_windows_radios() -> Dict[str, Any]:
    """Run read-only package-identity and Bluetooth PnP probes."""
    package_identity = query_package_identity()
    bluetooth_devices = query_present_bluetooth_devices()
    return build_diagnostic_report(package_identity, bluetooth_devices)


def main() -> int:
    print(json.dumps(diagnose_windows_radios(), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
