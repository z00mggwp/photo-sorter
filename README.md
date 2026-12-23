> **Note:** This project is no longer actively developed. The code and releases stay available.

# photo-sorter

[![CI](https://github.com/z00mggwp/photo-sorter/actions/workflows/ci.yml/badge.svg)](https://github.com/z00mggwp/photo-sorter/actions/workflows/ci.yml)

**Ten years of photos in one messy folder → `2024/01`, `2024/02`, … It shows the plan first, and you can undo it.**

```sh
pip install git+https://github.com/z00mggwp/photo-sorter

photo-sorter ~/Pictures/phone ~/Pictures/sorted           # show the plan, change nothing
photo-sorter ~/Pictures/phone ~/Pictures/sorted --copy    # do it, keep the originals
photo-sorter --undo ~/Pictures/sorted                     # put everything back
```

```
1284 photos and videos, 96 already there
    1101  date stored in the photo
      74  date stored in the video
      88  date in the file name
      21  file date only (may be wrong)
```

## Careful with your memories

- Nothing changes until you add `--copy` or `--move`
- Never overwrites: two different `IMG_0001.jpg` become `IMG_0001.jpg` and `IMG_0001 (2).jpg`
- Identical copies are recognised by content and not copied twice. With `--move`, extra copies stay where they are
- Every step is written to a log before it happens, so `--undo` works even if the run was interrupted
- Undo deletes a copy only when the original is still there and identical

## Where the date comes from

1. The date in the photo (JPG, HEIC, PNG, WebP, TIFF and TIFF-based raw such as DNG, CR2, NEF, ARW) or video (MP4, MOV)
2. For photos, the Google Takeout capture time in a matching file such as `photo.jpg.json` or `photo.jpg.supplemental-metadata.json`, converted to local time. The JSON file stays in place
3. The file name, such as `IMG_20240131_174500` or `Screenshot 2024-01-31`
4. The file date, which is often just the day you copied it. Use `--skip-unsure` to leave those out

## Options

- `--layout "%Y/%m-%B"`: any [strftime pattern](https://docs.python.org/3/library/datetime.html#format-codes) for folders
- `-v`: list every file

Python 3.10+, no dependencies.

## License

MIT
