from engine.cli import main
from engine.process import hide_environment

hide_environment()

raise SystemExit(main())
