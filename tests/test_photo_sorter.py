import contextlib
import io
import os
import struct
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import photo_sorter as ps


def tiff(date: str, order: str = "<") -> bytes:
    head = (b"II*\0" if order == "<" else b"MM\0*") + struct.pack(order + "I", 8)
    main = struct.pack(order + "HHHIII", 1, 0x8769, 4, 1, 26, 0)
    sub = struct.pack(order + "HHHIII", 1, 0x9003, 2, 20, 44, 0)
    return head + main + sub + date.encode() + b"\0"


def jpeg(date: str, body: bytes = b"pixels") -> bytes:
    block = b"Exif\0\0" + tiff(date)
    return b"\xff\xd8\xff\xe1" + struct.pack(">H", len(block) + 2) + block + body + b"\xff\xd9"


def mp4(when: datetime) -> bytes:
    seconds = int((when - datetime(1904, 1, 1, tzinfo=timezone.utc)).total_seconds())
    mvhd = struct.pack(">I4sB3xI", 100, b"mvhd", 0, seconds) + bytes(84)
    return struct.pack(">I4s", 16, b"ftyp") + bytes(8) + struct.pack(">I4s", 8 + len(mvhd), b"moov") + mvhd


class Dates(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def put(self, name, data):
        p = self.dir / name
        p.write_bytes(data)
        return p

    def test_exif(self):
        want = datetime(2021, 7, 4, 10, 20, 30)
        self.assertEqual(ps.exif_date(self.put("a.jpg", jpeg("2021:07:04 10:20:30"))), want)
        self.assertEqual(ps.exif_date(self.put("a.dng", tiff("2021:07:04 10:20:30", ">"))), want)
        self.assertEqual(ps.exif_date(self.put("a.heic", b"ftypheic" + bytes(50) + b"Exif\0\0" + tiff("2021:07:04 10:20:30"))), want)
        self.assertEqual(ps.exif_date(self.put("a.png", b"\x89PNG" + bytes(20) + b"eXIf" + tiff("2021:07:04 10:20:30"))), want)
        for bad in (b"", b"\xff\xd8", jpeg("0000:00:00 00:00:00"), b"Exif\0\0II*\0\xff\xff\xff\xff"):
            self.assertIsNone(ps.exif_date(self.put("bad.jpg", bad)))

    def test_video(self):
        when = datetime(2022, 3, 5, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(ps.video_date(self.put("a.mp4", mp4(when))), when.astimezone().replace(tzinfo=None))
        for bad in (b"", b"\0\0\0\x03moov", mp4(datetime(1904, 1, 1, tzinfo=timezone.utc))):
            self.assertIsNone(ps.video_date(self.put("bad.mp4", bad)))

    def test_takeout_after_exif_before_name(self):
        photo = self.put("IMG_20240131.jpg", b"no metadata")
        self.put("IMG_20240131.jpg.json", b'{"photoTakenTime":{"timestamp":"1609459200"}}')
        expected = datetime(2021, 1, 1, tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
        self.assertEqual(ps.find_date(photo), (expected, "takeout"))
        photo.write_bytes(jpeg("2022:03:05 12:00:00"))
        self.assertEqual(ps.find_date(photo), (datetime(2022, 3, 5, 12), "photo"))

    def test_takeout_names_of_newer_exports(self):
        expected = datetime(2021, 1, 1, tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
        for photo, sidecar in (
            ("a.jpg", "a.jpg.supplemental-metadata.json"),
            ("b.jpg", "b.jpg.supplemental-me.json"),
            ("c(1).jpg", "c.jpg.supplemental-metadata(1).json"),
            ("d(2).jpg", "d.jpg(2).json"),
        ):
            with self.subTest(sidecar):
                self.put(sidecar, b'{"photoTakenTime":{"timestamp":"1609459200"}}')
                self.assertEqual(ps.find_date(self.put(photo, b"no metadata")), (expected, "takeout"))
        # The JSON of the first photo does not belong to the second
        self.put("e.jpg.json", b'{"photoTakenTime":{"timestamp":"1609459200"}}')
        self.assertEqual(ps.find_date(self.put("e(1).jpg", b"no metadata"))[1], "file")

    def test_bad_takeout_falls_back(self):
        photo = self.put("IMG_20240131.jpg", b"no metadata")
        for data in (
            b"{", b"\xff", b"[]", b'{"photoTakenTime":null}',
            b'{"photoTakenTime":{"timestamp":true}}',
            b'{"photoTakenTime":{"timestamp":1609459200.5}}',
            b'{"photoTakenTime":{"timestamp":"0"}}',
            b'{"photoTakenTime":{"timestamp":"9999999999"}}',
            b'{"photoTakenTime":{"timestamp":"1609459200000"}}',
            b'{"photoTakenTime":{"timestamp":"1609459200"}}' + b" " * ps.HEAD,
        ):
            with self.subTest(data=data[:60]):
                self.put("IMG_20240131.jpg.json", data)
                self.assertEqual(ps.find_date(photo), (datetime(2024, 1, 31), "name"))
        plain = self.put("plain.jpg", b"no metadata")
        self.put("plain.jpg.json", b"{}")
        self.assertEqual(ps.find_date(plain), (datetime.fromtimestamp(plain.stat().st_mtime), "file"))

    def test_takeout_ignores_symlinks(self):
        photo = self.put("IMG_20240131.jpg", b"no metadata")
        other = self.put("other.json", b'{"photoTakenTime":{"timestamp":"1609459200"}}')
        try:
            (self.dir / "IMG_20240131.jpg.json").symlink_to(other)
        except OSError as exc:
            self.skipTest(f"symlinks not available: {exc}")
        self.assertEqual(ps.find_date(photo), (datetime(2024, 1, 31), "name"))

    def test_names(self):
        self.assertEqual(ps.name_date("IMG_20240131_174500"), datetime(2024, 1, 31, 17, 45))
        self.assertEqual(ps.name_date("Screenshot 2024-01-31 at 17.45.00"), datetime(2024, 1, 31, 17, 45))
        self.assertEqual(ps.name_date("IMG-20240131-WA0007"), datetime(2024, 1, 31))
        for name in ("DSC_0001", "20241399", "1234567890123", "holiday"):
            self.assertIsNone(ps.name_date(name), name)


class Sorting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src, self.out = Path(self.tmp.name, "in"), Path(self.tmp.name, "out")
        for name, data in {
            "a/one.jpg": jpeg("2021:07:04 10:20:30"),
            "b/one.jpg": jpeg("2021:07:09 10:20:30", b"other"),
            "b/copy/one.jpg": jpeg("2021:07:04 10:20:30"),
            "IMG_20200102_030405.png": b"png",
            "notes.txt": b"no",
            ".hidden/x.jpg": b"no",
        }.items():
            p = self.src / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        self.before = self.tree(self.src)

    def tree(self, root):
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and p.name != ps.LOG}

    def cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return ps.main([str(a) for a in args]), out.getvalue()

    def test_plan_changes_nothing(self):
        code, out = self.cli(self.src, self.out)
        self.assertEqual(code, 0)
        self.assertIn("4 photos and videos, 1 already there", out)
        self.assertIn("Nothing was changed", out)
        self.assertFalse(self.out.exists())

    def test_takeout_is_not_skipped_as_unsure(self):
        (self.src / "plain.jpg").write_bytes(b"no metadata")
        (self.src / "plain.jpg.json").write_text('{"photoTakenTime":{"timestamp":1609459200}}')
        code, out = self.cli(self.src, self.out, "--skip-unsure")
        self.assertEqual(code, 0)
        self.assertIn("1  date in Google Takeout JSON", out)

    def test_copy_then_again_then_undo(self):
        self.assertEqual(self.cli(self.src, self.out, "--copy")[0], 0)
        self.assertEqual(set(self.tree(self.out)), {"2020/01/IMG_20200102_030405.png", "2021/07/one.jpg", "2021/07/one (2).jpg"})
        self.assertEqual(self.tree(self.src), self.before)
        self.assertIn("4 already there", self.cli(self.src, self.out)[1])
        code, out = self.cli("--undo", self.out)
        self.assertEqual((code, self.tree(self.out)), (0, {}), out)
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(self.cli("--undo", self.out)[0], 1)

    def test_move_and_undo_restores_everything(self):
        self.assertEqual(self.cli(self.src, self.out, "--move")[0], 0)
        self.assertEqual(set(self.tree(self.src)), {"b/copy/one.jpg", "notes.txt", ".hidden/x.jpg"} if (self.src / "b/copy/one.jpg").exists() else {"a/one.jpg", "notes.txt", ".hidden/x.jpg"})
        self.assertEqual(self.cli("--undo", self.out)[0], 0)
        self.assertEqual(self.tree(self.src), self.before)

    def test_undo_never_deletes_the_only_copy(self):
        self.cli(self.src, self.out, "--copy")
        (self.src / "IMG_20200102_030405.png").unlink()
        code, out = self.cli("--undo", self.out)
        self.assertEqual(code, 1)
        self.assertIn("kept", out)
        self.assertIn("2020/01/IMG_20200102_030405.png", self.tree(self.out))

    def test_target_inside_source_and_unsure(self):
        plain = self.src / "plain.jpg"
        plain.write_bytes(b"x")
        os.utime(plain, (1.5e9, 1.5e9))
        inside = self.src / "sorted"
        self.assertEqual(self.cli(self.src, inside, "--copy", "--skip-unsure")[0], 0)
        self.assertNotIn("2017/07/plain.jpg", self.tree(inside))
        self.assertIn("4 photos and videos, 4 already there", self.cli(self.src, inside, "--skip-unsure")[1])


if __name__ == "__main__":
    unittest.main()
