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


class PreflightTests(unittest.TestCase):
    target = "00112233-4455-6677-8899-aabbccddeeff"
    failure = (1, "", "Partition metadata unavailable, ambiguous or unsupported.\n")

    def setUp(self):
        disk = gpt("Apple_APFS", "Linux Filesystem")
        disk["Size"] = 8 << 20
        self.items = {"physical": {"AllDisksAndPartitions": [disk]},
                      "disk7": dict(disk, WholeDisk=True, Internal=True,
                                    VirtualOrPhysical="Physical", DeviceBlockSize=4096)}
        for index, row in enumerate(disk["Partitions"], 1):
            row.update(Size=2 << 20, MountPoint="", DiskUUID=self.target if index == 2
                       else "99887766-5544-3322-1100-aa9988776655")
            self.items[row["DeviceIdentifier"]] = dict(
                row, ParentWholeDisk="disk7", Internal=True, WholeDisk=False,
                DeviceBlockSize=4096, PartitionMapPartition=True,
                PartitionMapPartitionOffset=(2 * index - 1) << 20,
            )
        self.items["disk7s1"]["APFSContainerReference"] = "disk8"
        self.row = disk["Partitions"][1]
        self.info = self.items["disk7s2"]
        self.calls = []

    def invoke(self, selected=None, fmt=plistlib.FMT_BINARY, change=None):
        def run(cmd, **kw):
            self.calls.append(cmd)
            if change and len(self.calls) == 5:
                change()
            raw = plistlib.dumps(self.items[cmd[-1]], fmt=fmt)
            return subprocess.CompletedProcess(cmd, 0, raw, b"private")

        out, err = io.StringIO(), io.StringIO()
        data = (self.target if selected is None else selected) + "\n"
        with patch.object(sys, "platform", "darwin"), patch.object(sys, "stdin", io.StringIO(data)), \
                patch.object(subprocess, "run", side_effect=run), redirect_stdout(out), redirect_stderr(err):
            status = storage.preflight()
        return status, out.getvalue(), err.getvalue()

    def test_metadata_only(self):
        for kind, fmt in (("Linux Filesystem", plistlib.FMT_BINARY),
                          ("B921B045-1DF0-41C3-AF44-4C6F280D3FAE", plistlib.FMT_XML)):
            self.row["Content"] = self.info["Content"] = kind
            self.calls.clear()
            self.assertEqual(self.invoke(self.target.upper(), fmt), (0,
                             "One Linux GPT candidate matched. Filesystem and encryption unverified. Disk access blocked.\n", ""))
            commands = [["/usr/sbin/diskutil", "list", "-plist", "internal", "physical"]]
            commands += [["/usr/sbin/diskutil", "info", "-plist", n] for n in ("disk7", "disk7s1", "disk7s2")]
            self.assertEqual(self.calls, commands * 2)

    def apple_fabric(self, controller="AppleANS3NVMeController"):
        disk, = self.items["physical"]["AllDisksAndPartitions"]
        parent = self.items["disk7"]
        parent.update(VirtualOrPhysical="Unknown", BusProtocol="Apple Fabric", SolidState=True,
                      DeviceTreePath=f"IODeviceTree:/arm-io/ans@8F400000/iop-ans-nub/{controller}",
                      Removable=False, Ejectable=False, ParentWholeDisk="disk7")
        for row in disk["Partitions"]:
            info = self.items[row["DeviceIdentifier"]]
            info.update(BusProtocol=parent["BusProtocol"], DeviceTreePath=parent["DeviceTreePath"],
                        SolidState=True, Removable=False, Ejectable=False)
        return disk, parent

    def test_apple_fabric(self):
        disk, parent = self.apple_fabric()
        for fmt in (plistlib.FMT_XML, plistlib.FMT_BINARY):
            self.assertEqual(self.invoke(fmt=fmt)[0], 0)
        self.info["VirtualOrPhysical"] = "Unknown"
        parent["VirtualOrPhysical"] = "Physical"
        self.assertEqual(self.invoke()[0], 0)
        with patch.dict(self.info, DeviceTreePath=parent["DeviceTreePath"].replace("8F400000", "8F410000")):
            self.assertEqual(self.invoke(), self.failure)
        with patch.dict(self.row, PartitionMapPartition=False), patch.dict(parent, PartitionMapPartition=True):
            self.assertEqual(self.invoke(), self.failure)
        for row in (disk, parent, *disk["Partitions"], self.items["disk7s1"], self.info):
            with patch.dict(row, VirtualOrPhysical="Virtual"):
                self.assertEqual(self.invoke(), self.failure)
        self.calls.clear()
        self.assertEqual(self.invoke(change=lambda: self.info.update(BusProtocol="USB")), self.failure)

    def test_apple_fabric_cgv2(self):
        _, parent = self.apple_fabric("AppleANS3CGv2Controller")
        self.assertEqual(self.invoke()[0], 0)
        with patch.dict(self.info, DeviceTreePath=parent["DeviceTreePath"].replace("CGv2", "NVMe")):
            self.assertEqual(self.invoke(), self.failure)
        for other in ("AppleANS4CGv2Controller", "AppleANS3CGv3Controller", "AppleANS3CGv2Controller/child"):
            with self.subTest(controller=other):
                self.apple_fabric(other)
                self.assertEqual(self.invoke(), self.failure)

    def test_apple_fabric_requires_parent_identity(self):
        with patch.dict(self.info, VirtualOrPhysical="Unknown"):
            self.assertEqual(self.invoke(), self.failure)
        disk, parent = self.apple_fabric()
        for key in ("VirtualOrPhysical", "BusProtocol", "DeviceTreePath", "SolidState", "Removable", "Ejectable"):
            with self.subTest(key=key), patch.dict(parent):
                del parent[key]
                self.assertEqual(self.invoke(), self.failure)
        for row in (disk, parent, self.row, self.info, self.items["disk7s1"]):
            for key, value in (("VirtualOrPhysical", "Other"), ("DeviceBlockSize", 512), ("SolidState", False),
                               ("Internal", False), ("Removable", True), ("Ejectable", True), ("SystemImage", True),
                               ("BusProtocol", "USB"), ("DeviceTreePath", "IODeviceTree:/arm-io/ans@1234"),
                               ("ParentWholeDisk", "disk3"), ("DeviceNode", "/dev/disk3")):
                with self.subTest(record=row["DeviceIdentifier"], key=key), patch.dict(row, {key: value}):
                    self.assertEqual(self.invoke(), self.failure)

    def test_explicit_selector(self):
        for value in ("", "disk7s2", "linux", self.target + "x", self.target.replace("-", ""),
                      "00000000-0000-0000-0000-000000000000"):
            self.assertEqual(self.invoke(value), self.failure)
        self.assertFalse(self.calls)
        self.assertEqual(self.invoke("99887766-5544-3322-1100-aa9988776655"), self.failure)
        self.assertEqual(self.invoke("00112233-4455-6677-8899-aabbccddeefa"), self.failure)

    def test_non_linux_gpt_types(self):
        for kind in ("Apple_APFS", "EFI", "Apple_CoreStorage", "Linux LVM", "Linux LUKS",
                     "ca7d7ccb-63ed-4c53-861c-1742536059cc", "Linux Swap", "Linux"):
            self.row["Content"] = self.info["Content"] = kind
            self.assertEqual(self.invoke(), self.failure)

    def test_inconsistent_metadata(self):
        for record, values in (
            (self.items["disk7"], dict(VirtualOrPhysical="Virtual", Internal=False, WholeDisk=False,
                                       DeviceBlockSize=512, Content="FDisk_partition_scheme", Size=1 << 22)),
            (self.row, dict(MountPoint="/private", DeviceIdentifier="-plist", DiskUUID=self.items["disk7s1"]["DiskUUID"])),
            (self.info, dict(WholeDisk=True, Internal=False, DiskUUID=self.items["disk7s1"]["DiskUUID"],
                             ParentWholeDisk="disk1", PartitionMapPartition=1, Size=123, Content="Apple_APFS",
                             APFSContainerReference="disk8", CoreStorageLogicalVolumeUUID=self.target,
                             Encrypted=True, Fusion=True, RAIDSlice=True, Mounted=True, FilesystemType="lvm",
                             MountPoint="/private", DeviceBlockSize=True, IOKitSize=0)),
        ):
            for key, value in values.items():
                with self.subTest(key=key), patch.dict(record, {key: value}):
                    self.assertEqual(self.invoke(), self.failure)
        self.assertFalse(any(c[-1] == "-plist" for c in self.calls))

    def test_missing_and_invalid_fields(self):
        with patch.dict(self.row):
            del self.row["DiskUUID"]
            self.assertEqual(self.invoke(), self.failure)
        for key in ("MountPoint", "DiskUUID", "DeviceBlockSize", "PartitionMapPartitionOffset", "ParentWholeDisk"):
            with patch.dict(self.info):
                del self.info[key]
                self.assertEqual(self.invoke(), self.failure)
        for start in (False, 1, 4096, 1 << 20, 6 << 20, 7 << 20, "4096"):
            with patch.dict(self.info, PartitionMapPartitionOffset=start):
                self.assertEqual(self.invoke(), self.failure)

    def test_duplicate_or_stale(self):
        self.assertEqual(self.invoke(change=lambda: self.info.update(PartitionMapPartitionOffset=4 << 20)), self.failure)
        self.row["DiskUUID"] = self.info["DiskUUID"] = self.items["disk7s1"]["DiskUUID"]
        self.assertEqual(self.invoke(self.row["DiskUUID"]), self.failure)

    def test_list_uuid_disappears(self):
        self.assertEqual(self.invoke(change=lambda: self.row.pop("DiskUUID")), self.failure)

    def test_candidates(self):
        disk = self.items["physical"]["AllDisksAndPartitions"][0]
        first = disk["Partitions"][0]
        first["Content"] = self.items["disk7s1"]["Content"] = "Linux Filesystem"
        del self.items["disk7s1"]["APFSContainerReference"]
        self.items["disk7s1"]["PartitionMapPartitionOffset"] = 24 << 10
        self.info["PartitionMapPartitionOffset"] = disk["Size"] - self.info["Size"] - (20 << 10)
        disk["Partitions"].reverse()
        with patch.object(storage, "metadata", side_effect=lambda *args: self.items[args[-1]]):
            choices = storage.candidates()
            self.assertEqual([c[2] for c in choices], ["disk7s1", "disk7s2"])
            self.assertEqual(choices[1], storage.snapshot(storage.partition_id(self.target)))
            for value in (dict(Encrypted=True), dict(Mounted=True), dict(FilesystemType="lvm")):
                with patch.dict(self.info, value):
                    self.assertEqual(storage.candidates(), choices[:1])
            with patch.dict(self.info, PartitionMapPartitionOffset=1 << 20), self.assertRaises(ValueError):
                storage.candidates()

    def test_non_mac_preflight(self):
        with patch.object(sys, "platform", "linux"), redirect_stderr(io.StringIO()):
            with patch.object(subprocess, "run") as run:
                self.assertEqual(storage.preflight(), 1)
                run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
