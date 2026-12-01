"""Tests for src/igor/devices.py.

Covers US-2 AC-1 through AC-4.
"""
import textwrap
from pathlib import Path

import pytest
import yaml

from igor.errors import InventoryError, PortBlockedError, UnknownDeviceError


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

VALID_YAML = textwrap.dedent("""\
    - name: sw1
      type: ios
      console_host: 10.0.0.1
      console_port: 2
      description: "Test switch"
    - name: router1
      type: edgeos
      console_host: 10.0.0.1
      console_port: 5
      description: "Test router"
""")

PORT1_YAML = textwrap.dedent("""\
    - name: backbone
      type: ios
      console_host: 10.0.0.1
      console_port: 1
      description: "Backbone router (blocked)"
    - name: sw1
      type: ios
      console_host: 10.0.0.1
      console_port: 2
      description: "Normal switch"
""")


@pytest.fixture
def valid_inventory(tmp_path: Path) -> Path:
    p = tmp_path / "devices.yaml"
    p.write_text(VALID_YAML)
    return p


@pytest.fixture
def port1_inventory(tmp_path: Path) -> Path:
    p = tmp_path / "devices.yaml"
    p.write_text(PORT1_YAML)
    return p


@pytest.fixture
def missing_inventory(tmp_path: Path) -> Path:
    return tmp_path / "nonexistent.yaml"


@pytest.fixture
def invalid_yaml_inventory(tmp_path: Path) -> Path:
    p = tmp_path / "devices.yaml"
    p.write_text("{ not valid yaml: [")
    return p


# ---------------------------------------------------------------------------
# Loading and get()
# ---------------------------------------------------------------------------

class TestGetDevice:
    def test_load_known_device(self, valid_inventory):
        from igor.devices import load, get
        load(valid_inventory)
        device = get("sw1")
        assert device.name == "sw1"
        assert device.console_port == 2
        assert device.console_host == "10.0.0.1"

    def test_get_unknown_device_raises(self, valid_inventory):
        from igor.devices import load, get
        load(valid_inventory)
        with pytest.raises(UnknownDeviceError) as exc_info:
            get("nonexistent")
        assert "nonexistent" in exc_info.value.message

    def test_port1_device_raises_port_blocked(self, port1_inventory):
        from igor.devices import load, get
        load(port1_inventory)
        with pytest.raises(PortBlockedError) as exc_info:
            get("backbone")
        assert "backbone" in exc_info.value.message.lower() or \
               "port 1" in exc_info.value.message.lower() or \
               "7001" in exc_info.value.message


# ---------------------------------------------------------------------------
# list_all()
# ---------------------------------------------------------------------------

class TestListAll:
    def test_lists_devices_excluding_port1(self, port1_inventory):
        from igor.devices import load, list_all
        load(port1_inventory)
        devices = list_all()
        names = [d.name for d in devices]
        assert "sw1" in names
        assert "backbone" not in names

    def test_lists_all_valid_devices(self, valid_inventory):
        from igor.devices import load, list_all
        load(valid_inventory)
        devices = list_all()
        names = {d.name for d in devices}
        assert names == {"sw1", "router1"}

    def test_list_all_empty_when_all_blocked(self, tmp_path):
        from igor.devices import load, list_all
        p = tmp_path / "devices.yaml"
        p.write_text("- name: bb\n  type: ios\n  console_host: 10.0.0.1\n  console_port: 1\n  description: blocked\n")
        load(p)
        assert list_all() == []


# ---------------------------------------------------------------------------
# Error conditions
# ---------------------------------------------------------------------------

class TestInventoryErrors:
    def test_missing_file_raises_inventory_error(self, missing_inventory):
        from igor.devices import load
        with pytest.raises(InventoryError) as exc_info:
            load(missing_inventory)
        assert "inventory" in exc_info.value.message.lower() or \
               str(missing_inventory) in exc_info.value.message or \
               "load" in exc_info.value.message.lower()

    def test_invalid_yaml_raises_inventory_error(self, invalid_yaml_inventory):
        from igor.devices import load
        with pytest.raises(InventoryError):
            load(invalid_yaml_inventory)

    def test_get_without_load_raises_inventory_error(self, tmp_path):
        """Calling get() before load() should raise InventoryError."""
        import importlib
        import igor.devices as devices_mod
        # Reset state by reloading
        importlib.reload(devices_mod)
        with pytest.raises(InventoryError):
            devices_mod.get("anything")


# ---------------------------------------------------------------------------
# DeviceRecord fields
# ---------------------------------------------------------------------------

class TestDeviceRecord:
    def test_device_record_has_expected_fields(self, valid_inventory):
        from igor.devices import load, get
        load(valid_inventory)
        d = get("sw1")
        assert d.name == "sw1"
        assert d.type == "ios"
        assert d.console_host == "10.0.0.1"
        assert d.console_port == 2
        assert d.description == "Test switch"
