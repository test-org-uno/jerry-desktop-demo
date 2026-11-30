import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts.diagnose_windows_radios import (
    build_diagnostic_report,
    query_present_bluetooth_devices,
)


class TestWindowsRadioDiagnostics(unittest.TestCase):
    def test_pnp_query_parses_single_device_object(self):
        runner = Mock(return_value=SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"Status": "OK", "FriendlyName": "Bluetooth Adapter"}),
            stderr="",
        ))

        result = query_present_bluetooth_devices(runner=runner)

        self.assertEqual(result["status"], "devices_found")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["devices"], [{
            "status": "OK",
            "friendly_name": "Bluetooth Adapter",
        }])
        args, kwargs = runner.call_args
        self.assertIn("Get-PnpDevice", args[0][-1])
        self.assertEqual(kwargs["shell"] if "shell" in kwargs else False, False)
        self.assertEqual(kwargs["timeout"], 15)

    def test_pnp_query_handles_empty_device_list_without_claiming_no_hardware(self):
        runner = Mock(return_value=SimpleNamespace(
            returncode=0, stdout="[]", stderr=""
        ))

        result = query_present_bluetooth_devices(runner=runner)
        report = build_diagnostic_report(
            {"status": "unpackaged"},
            result,
            os_name="nt",
            os_version="Windows test",
        )

        self.assertEqual(result["status"], "no_present_devices_reported")
        self.assertIn("does not prove", report["bluetooth_pnp"]["interpretation"])
        self.assertIn("not evidence", report["important"])
        self.assertTrue(report["read_only"])

    def test_pnp_query_handles_command_failure(self):
        runner = Mock(return_value=SimpleNamespace(
            returncode=1, stdout="", stderr="Access denied"
        ))

        result = query_present_bluetooth_devices(runner=runner)

        self.assertEqual(result["status"], "query_error")
        self.assertIn("Access denied", result["error"])

    def test_pnp_query_handles_invalid_json(self):
        runner = Mock(return_value=SimpleNamespace(
            returncode=0, stdout="not-json", stderr=""
        ))

        result = query_present_bluetooth_devices(runner=runner)

        self.assertEqual(result["status"], "query_error")
        self.assertIn("parse", result["error"].lower())

    def test_unpacked_process_is_not_misreported_as_having_radios_capability(self):
        report = build_diagnostic_report(
            {"status": "unpackaged"},
            {"status": "devices_found", "devices": [{"status": "OK"}]},
            os_name="nt",
            os_version="Windows test",
        )

        self.assertEqual(
            report["native_radio_control"]["status"],
            "unpackaged_runtime_support_unverified",
        )
        self.assertEqual(
            report["native_radio_control"]["requires_manifest_capability"],
            "radios",
        )
        self.assertEqual(report["bluetooth_pnp"]["status"], "devices_found")

    def test_packaged_process_still_requires_manifest_capability_confirmation(self):
        report = build_diagnostic_report(
            {"status": "packaged", "package_full_name": "Example_1.0_x64__publisher"},
            {"status": "no_present_devices_reported", "devices": []},
            os_name="nt",
            os_version="Windows test",
        )

        self.assertEqual(
            report["native_radio_control"]["status"],
            "package_capability_must_be_confirmed",
        )
        self.assertIn("manifest", report["native_radio_control"]["explanation"])

    def test_non_windows_platform_is_reported_as_unsupported(self):
        with patch(
            "scripts.diagnose_windows_radios.platform.system",
            return_value="Linux",
        ):
            report = build_diagnostic_report(
                {"status": "unsupported_platform"},
                {"status": "unsupported_platform", "devices": []},
                os_name="posix",
                os_version="Linux test",
            )

        self.assertEqual(report["platform"], "Linux")
        self.assertEqual(
            report["native_radio_control"]["status"],
            "unsupported_platform",
        )


if __name__ == "__main__":
    unittest.main()
