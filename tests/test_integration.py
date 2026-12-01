"""Integration smoke test.

Starts the fake console, calls run_show end-to-end through the server layer,
and asserts that raw device output appears in the result.

Uses dummy credentials only — no real hardware or env vars needed.

Covers US-5 AC-3 and US-6 AC-3.
"""
from __future__ import annotations

import os
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest


VALID_YAML = textwrap.dedent("""\
    - name: er4
      type: edgeos
      console_host: fake-digi
      console_port: 9
      description: "Fake demo device"
""")

DUMMY_ENV = {
    "IGOR_DIGI_PASSWORD": "integration-digi-dummy",
    "IGOR_DEVICE_USER": "integration-admin",
    "IGOR_DEVICE_PASSWORD": "integration-pass-dummy",
}


@pytest.fixture()
def loaded_inventory(tmp_path: Path):
    import importlib
    import igor.devices as devices_mod
    importlib.reload(devices_mod)
    p = tmp_path / "devices.yaml"
    p.write_text(VALID_YAML)
    devices_mod.load(p)
    return devices_mod


@pytest.fixture()
def server_mod(loaded_inventory):
    import importlib
    import igor.server as server
    importlib.reload(server)
    return server


class TestIntegration:
    def test_run_show_end_to_end_with_fake_console(self, server_mod):
        """Full path: server.run_show → allowlist → devices → serial (fake console)."""
        from igor.fake.console import spawn_fake_console, FULL_OUTPUT

        # Patch serial.run's spawn_fn default to use the fake console
        import igor.transports.serial as serial_mod

        original_run = serial_mod.run

        def run_with_fake(device, command):
            return original_run(device, command, spawn_fn=spawn_fake_console, session_timeout=1)

        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with patch.object(serial_mod, "run", side_effect=run_with_fake):
                result = server_mod.run_show("er4", "show interfaces")

        assert result["error"] is None, f"Unexpected error: {result['error']}"
        assert result["output"], "Expected non-empty output"
        # Raw device output from the fake console must be present
        assert "GigabitEthernet0/0" in result["output"], (
            f"Expected device output in result; got: {result['output']!r}"
        )
        assert "GigabitEthernet0/1" in result["output"]

    def test_integration_refusal_never_reaches_transport(self, server_mod):
        """A refused command returns a refusal without calling the transport."""
        import igor.transports.serial as serial_mod

        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with patch.object(serial_mod, "run") as mock_run:
                result = server_mod.run_show("er4", "configure")

        mock_run.assert_not_called()
        assert result["error"]
        assert "Refused" in result["error"]

    def test_integration_summary_present(self, server_mod):
        """Successful run_show includes a non-empty summary."""
        from igor.fake.console import spawn_fake_console
        import igor.transports.serial as serial_mod

        original_run = serial_mod.run

        def run_with_fake(device, command):
            return original_run(device, command, spawn_fn=spawn_fake_console, session_timeout=1)

        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with patch.object(serial_mod, "run", side_effect=run_with_fake):
                result = server_mod.run_show("er4", "show version")

        assert result["summary"], "Expected non-empty summary"

    def test_integration_credentials_not_in_output(self, server_mod):
        """Dummy credentials must not appear in the returned output."""
        from igor.fake.console import spawn_fake_console
        import igor.transports.serial as serial_mod

        original_run = serial_mod.run

        def run_with_fake(device, command):
            return original_run(device, command, spawn_fn=spawn_fake_console, session_timeout=1)

        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with patch.object(serial_mod, "run", side_effect=run_with_fake):
                result = server_mod.run_show("er4", "show interfaces")

        for secret in DUMMY_ENV.values():
            assert secret not in result["output"], (
                f"Credential {secret!r} found in output"
            )
