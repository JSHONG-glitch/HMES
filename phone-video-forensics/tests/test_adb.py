import pytest

from pvf import adb as adbmod
from pvf.adb import Adb, AdbError, parse_devices


def test_parse_devices():
    devs = parse_devices("List of devices attached\n"
                         "R3CN30ABCDE            device usb:1-2 product:a52sxq model:SM_A528B device:a52sxq transport_id:3\n"
                         "emulator-5554          unauthorized transport_id:5\n"
                         "0123456789ABCDEF       no permissions (user in plugdev group); see [http://x] usb:3-1\n")
    assert [d.serial for d in devs] == ["R3CN30ABCDE", "emulator-5554", "0123456789ABCDEF"]
    assert devs[0].usable and devs[0].model == "SM_A528B"
    assert devs[1].state == "unauthorized" and not devs[1].usable
    assert devs[2].state == "no permissions"
    assert "USB 디버깅 허용 필요" in devs[1].describe()


@pytest.fixture
def fake_adb(monkeypatch):
    outputs = {
        "id": "uid=2000(shell) gid=2000(shell)\n",
        "su -c id": "uid=0(root) gid=0(root)\n",
        "cat /proc/partitions": " major minor  #blocks  name\n\n 179 0 61071360 mmcblk0\n 179 1 1048576 mmcblk0p1\n 179 32 31166976 mmcblk1\n 179 33 31166000 mmcblk1p1\n 253 0 50000000 dm-0\n",
        "cat /proc/mounts": "/dev/block/dm-0 /data f2fs rw 0 0\n/dev/block/vold/public:179,33 /mnt/media_rw/1234-ABCD vfat rw 0 0\n",
        "ls -l /dev/block/by-name": "lrwxrwxrwx 1 root root 20 userdata -> /dev/block/mmcblk0p1\nlrwxrwxrwx 1 root root 20 boot -> /dev/block/mmcblk0p2\n",
    }

    def fake_shell(self, cmd, timeout=None, check=False):
        for key, val in outputs.items():
            if cmd.startswith(key) or cmd.startswith("su -c '" + key):
                return val
        if cmd.startswith("su -c"):
            inner = cmd[len("su -c "):].strip("'")
            return outputs.get(inner, "")
        return ""

    monkeypatch.setattr(Adb, "shell", fake_shell)
    monkeypatch.setattr(adbmod, "find_adb", lambda explicit=None: "/bin/true")
    return Adb("/bin/true", serial="FAKE")


def test_root_detection_and_quoting(fake_adb):
    assert fake_adb.detect_root() == "su -c"
    assert fake_adb.root_cmd("dd if=/dev/block/mmcblk1 bs=4194304 2>/dev/null") == \
        "su -c 'dd if=/dev/block/mmcblk1 bs=4194304 2>/dev/null'"


def test_list_partitions(fake_adb):
    fake_adb.detect_root()
    parts = {p.name: p for p in fake_adb.list_partitions()}
    assert parts["userdata"].path == "/dev/block/mmcblk0p1" and parts["userdata"].size == 1048576 * 1024
    assert parts["mmcblk1"].note.startswith("외장 SD카드")
    assert parts["mmcblk1p1"].mountpoint == "/mnt/media_rw/1234-ABCD" and parts["mmcblk1p1"].fstype == "vfat"
    assert parts["mmcblk1p1"].size == 31166000 * 1024
    assert parts["dm-0"].mountpoint == "/data" and "userdata" in parts["dm-0"].note


def test_no_root_raises(monkeypatch):
    monkeypatch.setattr(adbmod, "find_adb", lambda explicit=None: "/bin/true")
    a = Adb("/bin/true")
    a.su_style = "none"
    with pytest.raises(AdbError):
        a.root_cmd("id")


def test_encryption_note():
    assert "FBE" in Adb.encryption_note({"crypto_state": "encrypted", "crypto_type": "file"})
    assert "FDE" in Adb.encryption_note({"crypto_state": "encrypted", "crypto_type": "block"})
    assert "암호화되지 않" in Adb.encryption_note({"crypto_state": "unencrypted"})
