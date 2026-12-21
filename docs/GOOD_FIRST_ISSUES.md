# Good first issues

## 1. Keep sidecar files together

Move `.xmp`, `.aae` and Live Photo `.mov` files along with the photo of the same name.

## 2. Read Google Takeout JSON

Google Takeout puts the date in `photo.jpg.json`. Use it when the photo has no date of its own.

## 3. Progress display

Show how many files are done during a long copy, without extra packages.

## 4. Filter by date

Add `--from 2023-01-01` and `--until 2023-12-31`.

## 5. Rename by date

Add `--rename "%Y-%m-%d %H.%M.%S"` to name files by the time they were taken. Undo must restore the old names.
