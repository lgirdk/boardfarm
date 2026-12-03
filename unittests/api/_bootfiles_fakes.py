"""Test doubles shared by the boot-file unit tests."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from boardfarm3.devices.base_devices import BoardfarmDevice
from boardfarm3.templates.wan import WAN


class LocalShell:
    """``WanShell`` that runs commands with the local bash, on local paths."""

    def __init__(self) -> None:
        self.commands: list[str] = []

    def run(self, command: str) -> tuple[int, str]:
        self.commands.append(command)
        done = subprocess.run(  # noqa: S603
            ["bash", "-c", command],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode, done.stdout + done.stderr

    def fetch(self, remote_path: str, local_path: Path) -> None:
        shutil.copyfile(remote_path, local_path)

    def put(self, local_path: Path, remote_path: str) -> None:
        shutil.copyfile(local_path, remote_path)


class FakeWan:
    """WAN stand-in: resolved through ``templates``, carries the tftp dir."""

    templates = (WAN, BoardfarmDevice)

    def __init__(self, tftpboot_dir: str) -> None:
        self._tftpboot_dir = tftpboot_dir


class FakeSW:
    """CPE software stand-in recording what it was asked to encode."""

    def __init__(self) -> None:
        self.cm_texts: list[str] = []
        self.mta_texts: list[str] = []
        self.fail = False
        self.boot_file = "CM TEXT"
        self.mta_boot_file = "MTA TEXT"

    def get_boot_file(self) -> str:
        return self.boot_file

    def get_mta_boot_file(self) -> str:
        return self.mta_boot_file

    def _get_device_mibs_path(self) -> list[str]:
        return ["/m1", "/m2"]

    def _encode(self, text: str, suffix: str) -> Path:
        if self.fail:
            msg = "encoding failed"
            raise RuntimeError(msg)
        handle, name = tempfile.mkstemp(suffix=suffix)
        os.close(handle)
        Path(name).write_bytes(b"ENC:" + text.encode())
        return Path(name)

    def _encode_cm_config(self, text: str) -> Path:
        self.cm_texts.append(text)
        return self._encode(text, ".cfg")

    def _encode_mta_config(self, text: str) -> Path:
        self.mta_texts.append(text)
        return self._encode(text, ".bin")


class FakeCpe:
    """CPE stand-in exposing ``sw``."""

    templates = (BoardfarmDevice,)

    def __init__(self, sw: FakeSW) -> None:
        self.sw = sw


class ITCProvisioner:  # the name is what the agent detects
    """ITC provisioner stand-in."""

    templates = (BoardfarmDevice,)


class FakeDM:
    """Device manager stand-in."""

    def __init__(self, devices: dict[str, Any]) -> None:
        self.devices = devices

    def get_devices_by_type(self, template: type) -> dict[str, Any]:
        return {
            name: device
            for name, device in self.devices.items()
            if isinstance(device, template) or template in device.templates
        }
