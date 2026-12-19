from engine.cli import main  # CLI_ENTRYPOINT shim for the rewritten engine (epic #158)
from engine.process import hide_environment

hide_environment()
raise SystemExit(main())
