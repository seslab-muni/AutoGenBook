from engine.process import start_engine_process

start_engine_process()  # before `engine.cli` (and anything it imports) can load numpy

from engine.cli import main  # noqa: E402  CLI_ENTRYPOINT shim for the rewritten engine (epic #158)

raise SystemExit(main())
