from engine.process import start_engine_process

start_engine_process()  # before `engine.cli` (and anything it imports) can load numpy

from engine.cli import main  # noqa: E402

raise SystemExit(main())
