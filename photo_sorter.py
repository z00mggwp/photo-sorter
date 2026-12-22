"""photo-sorter: put photos and videos into date folders, safely, with undo."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import struct
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

__version__ = "0.1.0"

PHOTOS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff", ".dng", ".cr2", ".nef", ".arw", ".gif"}
VIDEOS = {".mp4", ".mov", ".m4v", ".3gp"}
LOG = ".photo-sorter-log.jsonl"
HEAD = 4 * 1024 * 1024  # EXIF sits near the start of a file


# ---------- finding the date ----------


def _valid(*parts: int) -> datetime | None:
    try:
        d = datetime(*parts)
    except ValueError:
        return None
    return d if 1990 <= d.year <= datetime.now().year + 1 else None


def _tiff_date(b: bytes) -> datetime | None:
    """Date taken from a TIFF/EXIF block."""
    order = {b"II": "<", b"MM": ">"}.get(b[:2])
    if not order or len(b) < 8:
        return None

    def entries(at: int) -> dict[int, tuple[int, int]]:
        (n,) = struct.unpack_from(order + "H", b, at)
        out = {}
        for i in range(min(n, 500)):
            tag, _, count, value = struct.unpack_from(order + "HHII", b, at + 2 + i * 12)
            out[tag] = (count, value)
        return out

    try:
        main = entries(struct.unpack_from(order + "I", b, 4)[0])
        sub = entries(main[0x8769][1]) if 0x8769 in main else {}
        for table, tag in ((sub, 0x9003), (sub, 0x9004), (main, 0x0132)):
            if tag in table:
                at = table[tag][1]
                m = re.match(rb"(\d{4}):(\d\d):(\d\d) (\d\d):(\d\d):(\d\d)", b[at : at + 19])
                if m and (d := _valid(*map(int, m.groups()))):
                    return d
    except struct.error:
        pass  # damaged EXIF: fall back to other sources
    return None


def exif_date(path: Path) -> datetime | None:
    with path.open("rb") as f:
        b = f.read(HEAD)
    if b[:4] in (b"II*\0", b"MM\0*"):  # TIFF and most raw formats
        return _tiff_date(b)
    # JPEG, HEIC and WebP carry the same block after an "Exif" marker; PNG has it in an eXIf chunk.
    for marker in (b"Exif\0\0", b"eXIf", b"EXIF"):
        at = b.find(marker)
        while at >= 0:
            start = at + len(marker) + (4 if marker == b"EXIF" else 0)
            if d := _tiff_date(b[start : start + 256 * 1024]):
                return d
            at = b.find(marker, at + 1)
    return None


def video_date(path: Path) -> datetime | None:
    """Creation time from the mvhd box of an MP4/MOV file, converted from UTC to local time."""
    size = path.stat().st_size
    with path.open("rb") as f:

        def find(name: bytes, start: int, end: int) -> tuple[int, int] | None:
            at = start
            while at + 8 <= end:
                f.seek(at)
                length, kind = struct.unpack(">I4s", f.read(8))
                head = 8
                if length == 1:
                    length = struct.unpack(">Q", f.read(8))[0]
                    head = 16
                elif length == 0:
                    length = end - at
                if length < head:
                    return None
                if kind == name:
                    return at + head, min(end, at + length)
                at += length
            return None

        try:
            moov = find(b"moov", 0, size)
            mvhd = moov and find(b"mvhd", *moov)
            if not mvhd:
                return None
            f.seek(mvhd[0])
            version = f.read(4)[0]
            (seconds,) = struct.unpack(">Q" if version else ">I", f.read(8 if version else 4))
            when = datetime(1904, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)
            local = when.astimezone().replace(tzinfo=None)
        except (struct.error, IndexError, OverflowError, OSError, ValueError):
            return None
    return local if _valid(local.year, 1, 1) else None


def _sidecar_names(name: str) -> list[str]:
    """What Takeout calls the JSON of a photo. Newer exports add ".supplemental-metadata", often cut short.

    The number of a second photo moves: "a(1).jpg" has "a.jpg(1).json" or "a.jpg.supplemental-metadata(1).json".
    """
    pairs = [(name, "")]
    if m := re.fullmatch(r"(.+)(\(\d+\))(\.\w+)", name):
        pairs.append((m[1] + m[3], m[2]))
    word = "supplemental-metadata"
    return [f"{plain}{middle}{number}.json" for plain, number in pairs for middle in ["", *(f".{word[:n]}" for n in range(len(word), 0, -1))]]


def takeout_date(path: Path) -> datetime | None:
    """Local capture time from the Google Takeout JSON beside a photo."""
    for name in _sidecar_names(path.name):
        if d := _sidecar_date(path.with_name(name)):
            return d
    return None


def _sidecar_date(sidecar: Path) -> datetime | None:

    def open_regular(name: str, flags: int) -> int:
        return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0))

    try:
        if not stat.S_ISREG(sidecar.lstat().st_mode):
            return None
        with open(sidecar, "rb", opener=open_regular) as f:
            data = f.read(HEAD + 1)
        if len(data) > HEAD:
            return None
        stamp = json.loads(data)["photoTakenTime"]["timestamp"]
        if not isinstance(stamp, (str, int)) or not re.fullmatch(r"[0-9]{1,10}", str(stamp)):
            return None
        local = datetime.fromtimestamp(int(stamp))
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return None
    return local if _valid(local.year, 1, 1) else None


def name_date(name: str) -> datetime | None:
    """Dates that phones and apps put in file names: IMG_20240131_174500, 2024-01-31 17.45.00, WA0001 names."""
    m = re.search(r"(?<!\d)(\d{4})([-_.]?)(\d\d)\2(\d\d)(?!\d)(?:[-_ T.]*(?:at )?(\d\d)[-_.:]?(\d\d)[-_.:]?(\d\d))?", name)
    if not m:
        return None
    y, mo, d = int(m[1]), int(m[3]), int(m[4])
    if m[5] and (full := _valid(y, mo, d, int(m[5]), int(m[6]), int(m[7]))):
        return full
    return _valid(y, mo, d)


def find_date(path: Path) -> tuple[datetime, str]:
    """The best date available and where it came from: photo, video, Takeout, name or file."""
    ext = path.suffix.lower()
    if ext in VIDEOS:
        if d := video_date(path):
            return d, "video"
    elif d := exif_date(path):
        return d, "photo"
    elif ext in PHOTOS and (d := takeout_date(path)):
        return d, "takeout"
    if d := name_date(path.stem):
        return d, "name"
    return datetime.fromtimestamp(path.stat().st_mtime), "file"


# ---------- planning ----------


@dataclass(frozen=True)
class Step:
    source: Path
    target: Path | None  # None: an identical copy is already there
    how: str


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def same(a: Path, b: Path) -> bool:
    return a.stat().st_size == b.stat().st_size and _digest(a) == _digest(b)


def collect(source: Path, target: Path) -> list[Path]:
    """All photos and videos under source, leaving out the target folder and hidden folders."""
    found = []
    for root, dirs, files in os.walk(source):
        here = Path(root)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and (here / d).resolve() != target.resolve())
        found += [here / f for f in sorted(files) if Path(f).suffix.lower() in PHOTOS | VIDEOS and not f.startswith(".")]
    return found


def plan(files: list[Path], target: Path, layout: str) -> list[Step]:
    steps = []
    taken: dict[str, Path] = {}  # lower-cased target -> the file that will be there
    for src in files:
        date, how = find_date(src)
        folder = target / date.strftime(layout)
        n = 1
        while True:
            dst = folder / (src.name if n == 1 else f"{src.stem} ({n}){src.suffix}")
            key = str(dst).lower()
            other = taken.get(key) or (dst if dst.exists() else None)
            if other is None:
                taken[key] = src
                steps.append(Step(src, dst, how))
                break
            if other != src and same(src, other):
                steps.append(Step(src, None, how))
                break
            n += 1
    return steps


# ---------- doing and undoing ----------


def apply(steps: list[Step], target: Path, move: bool) -> int:
    """Copy or move every step and log it before touching the file. Returns the number of files done."""
    target.mkdir(parents=True, exist_ok=True)
    done = 0
    with (target / LOG).open("a", encoding="utf-8") as log:
        log.write(json.dumps({"run": datetime.now().isoformat(timespec="seconds"), "move": move}) + "\n")
        for s in steps:
            if s.target is None:
                continue
            log.write(json.dumps({"from": str(s.source.resolve()), "to": str(s.target.resolve())}) + "\n")
            log.flush()
            s.target.parent.mkdir(parents=True, exist_ok=True)
            if s.target.exists():
                raise FileExistsError(f"{s.target} appeared while sorting; run again")
            if move:
                shutil.move(str(s.source), str(s.target))
            else:
                shutil.copy2(s.source, s.target)
            done += 1
    return done


def undo(target: Path) -> tuple[int, list[str]]:
    """Reverse the last run. Files that changed or are missing are reported and left alone."""
    log = target / LOG
    if not log.exists():
        raise FileNotFoundError(f"nothing to undo in {target}")
    lines = log.read_text("utf-8").splitlines()
    start = max((i for i, line in enumerate(lines) if '"run"' in line and "run" in json.loads(line)), default=None)
    if start is None:
        raise FileNotFoundError(f"nothing to undo in {target}")
    moved = json.loads(lines[start])["move"]
    done, problems = 0, []
    for line in reversed(lines[start + 1 :]):
        entry = json.loads(line)
        src, dst = Path(entry["from"]), Path(entry["to"])
        if not dst.exists():
            if not (moved and src.exists()):
                problems.append(f"missing: {dst}")
            continue
        if moved:
            if src.exists():
                problems.append(f"not moved back, a file is already there: {src}")
                continue
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
        else:
            if not src.exists() or not same(src, dst):
                problems.append(f"kept, the original is gone or different: {dst}")
                continue
            dst.unlink()
        done += 1
        folder = dst.parent
        while folder != target.resolve() and target.resolve() in folder.parents and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent
    rest = lines[:start]
    if rest:
        log.write_text("\n".join(rest) + "\n", "utf-8")
    else:
        log.unlink()
    return done, problems


HOW = {
    "photo": "date stored in the photo",
    "video": "date stored in the video",
    "takeout": "date in Google Takeout JSON",
    "name": "date in the file name",
    "file": "file date only (may be wrong)",
}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="photo-sorter", description="Sort photos and videos into date folders. Only shows the plan unless you add --copy or --move.")
    p.add_argument("source", type=Path, nargs="?", help="folder with your photos")
    p.add_argument("target", type=Path, nargs="?", help="folder for the sorted photos")
    p.add_argument("-l", "--layout", default="%Y/%m", help="folder pattern (default: %%Y/%%m, e.g. 2024/01)")
    act = p.add_mutually_exclusive_group()
    act.add_argument("--copy", action="store_true", help="copy the files")
    act.add_argument("--move", action="store_true", help="move the files")
    act.add_argument("--undo", type=Path, metavar="TARGET", help="reverse the last run in this folder")
    p.add_argument("--skip-unsure", action="store_true", help="leave out files where only the file date is known")
    p.add_argument("-v", "--verbose", action="store_true", help="list every file")
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args(argv)
    try:
        if args.undo:
            done, problems = undo(args.undo)
            print(f"Undid {done} files.")
            for x in problems:
                print(f"  {x}")
            return 1 if problems else 0
        if not args.source or not args.target:
            p.error("give a source and a target folder")
        if not args.source.is_dir():
            p.error(f"{args.source} is not a folder")
        layout = Path(datetime(2024, 1, 31).strftime(args.layout))
        if layout.is_absolute() or ".." in layout.parts:
            p.error("the layout must stay inside the target folder")
        steps = plan(collect(args.source, args.target), args.target, args.layout)
        unsure = [s for s in steps if s.how == "file"]
        if args.skip_unsure:
            steps = [s for s in steps if s.how != "file"]
        todo = [s for s in steps if s.target]
        print(f"{len(steps)} photos and videos, {len(steps) - len(todo)} already there")
        for how, n in Counter(s.how for s in steps).most_common():
            print(f"  {n:6}  {HOW[how]}")
        if args.skip_unsure and unsure:
            print(f"  {len(unsure):6}  skipped, date not certain")
        folders = Counter(str(s.target.parent.relative_to(args.target)) for s in todo)
        print()
        for folder, n in sorted(folders.items()):
            print(f"  {folder}  {n}")
        if args.verbose:
            print()
            for s in steps:
                print(f"  {s.source} -> {s.target or 'already there'}")
        if not (args.copy or args.move):
            print("\nNothing was changed. Add --copy or --move to do it.")
            return 0
        done = apply(steps, args.target, args.move)
        print(f"\n{'Moved' if args.move else 'Copied'} {done} files. To reverse: photo-sorter --undo \"{args.target}\"")
        return 0
    except OSError as e:
        print(f"photo-sorter: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
