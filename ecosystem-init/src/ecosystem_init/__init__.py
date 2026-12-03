"""Per-project ecosystem initializer, portable vault checker, and weekly handoff hygiene."""

from ecosystem_init.checker import CheckResult, check_vault_folder
from ecosystem_init.hygiene import HygieneReport, run_handoff_hygiene
from ecosystem_init.scaffolder import (
    CollisionError,
    EcosystemConfigError,
    init_project,
)

__all__ = [
    "CheckResult",
    "CollisionError",
    "EcosystemConfigError",
    "HygieneReport",
    "check_vault_folder",
    "init_project",
    "run_handoff_hygiene",
]
