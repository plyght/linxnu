import io
import plistlib
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import storage


def gpt(*types):
    return {
        "Content": "GUID_partition_scheme",
        "DeviceIdentifier": "disk7",
        "Partitions": [
            {
                "Content": kind,
                "DeviceIdentifier": f"disk7s{i}",
                "VolumeName": "Linux Filesystem",
                "MountPoint": "/Volumes/secret",
                "DiskUUID": "private",
                "Size": 987654321,
            } for i, kind in enumerate(types, 1)
        ],
    }


def listing(*disks, fmt=plistlib.FMT_XML):
    return plistlib.dumps({"AllDisksAndPartitions": list(disks)}, fmt=fmt)


class StorageTests(unittest.TestCase):
    def test_report(self):
        first = gpt("Apple_APFS_ISC", "Apple_APFS", "EFI", "Linux Filesystem",
                    "Linux_Filesystem", "Apple_APFS_Recovery")
        second = gpt("B921B045-1DF0-41C3-AF44-4C6F280D3FAE", "Linux Swap",
                     "0fc63daf-8483-4772-8e79-3d69d8477de4",
                     "ca7d7ccb-63ed-4c53-861c-1742536059cc",
                     "e6d6d379-f507-44c2-a23c-238f2a3df928")
        for fmt in (plistlib.FMT_XML, plistlib.FMT_BINARY):
            self.assertEqual(storage.summarize(listing(first, second, fmt=fmt)),
                             "Internal GPT type counts: ARM64 root=1, LUKS=1, LVM=1, data=3, other Linux=1")

    def test_ignores_names_and_non_gpt(self):
        other = gpt("Linux Filesystem")
        other["Content"] = "FDisk_partition_scheme"
        self.assertEqual(storage.summarize(listing(other)), "No internal physical GPT reported.")
        self.assertEqual(storage.summarize(listing(other, gpt("EFI", "Apple_APFS", "private"))),
                         "No recognized Linux partition types on internal GPT.")

    def invoke(self, raw=b"", error=None):
        result = subprocess.CompletedProcess([], 0, raw, b"secret")
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "platform", "darwin"), redirect_stdout(out), redirect_stderr(err):
            with patch.object(subprocess, "run", return_value=result, side_effect=error) as run:
                status = storage.main()
                run.assert_called_once_with(
                    ["/usr/sbin/diskutil", "list", "-plist", "internal", "physical"],
                    check=True, capture_output=True, timeout=15,
                )
        return status, out.getvalue(), err.getvalue()

    def test_redaction(self):
        status, out, err = self.invoke(listing(gpt("Linux secret", "private")))
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(out, "Internal GPT type counts: other Linux=1\n"
                         "Partition types alone cannot confirm filesystems, encryption or bootability.\n")

    def test_invalid_listing(self):
        for raw in (b"secret", plistlib.dumps({"secret": 1}), listing(gpt("Linux", 23)),
                    listing({"Content": "GUID_partition_scheme", "Partitions": "secret"}),
                    listing(gpt("Linux"), {"Content": "GUID_partition_scheme"})):
            self.assertEqual(self.invoke(raw), (1, "", "Unrecognized storage inventory format.\n"))

    def test_command_error(self):
        for error in (OSError("secret"), subprocess.CalledProcessError(1, "secret"),
                      subprocess.TimeoutExpired("secret", 15)):
            self.assertEqual(self.invoke(error=error), (1, "", "Storage inventory unavailable.\n"))

    def test_non_mac(self):
        with patch.object(sys, "platform", "linux"), redirect_stderr(io.StringIO()):
            with patch.object(subprocess, "run") as run:
                self.assertEqual(storage.main(), 1)
                run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
