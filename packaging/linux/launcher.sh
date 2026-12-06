#!/bin/sh
# -I: ignore user site-packages and PYTHON* variables; system packages (PyGObject) stay visible.
exec /usr/bin/python3 -I -c 'import sys; sys.path.insert(0, "/opt/mailroom/lib"); from @MODULE@ import main; sys.exit(main())' "$@"
