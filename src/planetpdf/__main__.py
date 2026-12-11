import sys

if sys.argv[1:2] == ["--reader"]:  # (the sandboxed reader: no window, no Qt; planetpdf/reader.py)
    from planetpdf.reader import main as reader_main

    raise SystemExit(reader_main())

from planetpdf.ui.app import main

raise SystemExit(main())
