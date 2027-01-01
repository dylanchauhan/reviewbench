"""Load and normalize the source-repo collection config."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from reviewbench import SCHEMA_VERSION


@dataclass
class RepoConfig:
    name: str
    install_commands: list[str]
    test_command: str
    scan_merged_prs: int
    max_candidates: int


@dataclass
class CollectConfig:
    schema_version: str
    language: str
    min_changed_lines: int
    min_additions: int
    max_changed_lines: int
    min_python_source_files: int
    max_files: int
    require_tests_changed_or_present: bool
    require_ci_success: bool
    repos: list[RepoConfig] = field(default_factory=list)

    def filters_dict(self) -> dict[str, Any]:
        return {
            "language": self.language,
            "min_changed_lines": self.min_changed_lines,
            "min_additions": self.min_additions,
            "max_changed_lines": self.max_changed_lines,
            "min_python_source_files": self.min_python_source_files,
            "max_files": self.max_files,
            "require_tests_changed_or_present": self.require_tests_changed_or_present,
            "require_ci_success": self.require_ci_success,
        }


def load_config(path: Path) -> CollectConfig:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    defaults = raw.get("defaults", {})
    repos: list[RepoConfig] = []
    for item in raw.get("repos", []):
        repos.append(
            RepoConfig(
                name=item["name"],
                install_commands=list(item.get("install_commands", ["python -m pip install -e ."])),
                test_command=item.get("test_command", "python -m pytest -q"),
                scan_merged_prs=int(
                    item.get("scan_merged_prs", defaults.get("scan_merged_prs", 80))
                ),
                max_candidates=int(
                    item.get("max_candidates_per_repo", defaults.get("max_candidates_per_repo", 15))
                ),
            )
        )
    return CollectConfig(
        schema_version=str(raw.get("schema_version", SCHEMA_VERSION)),
        language=str(raw.get("language", "python")),
        min_changed_lines=int(defaults.get("min_changed_lines", 4)),
        min_additions=int(defaults.get("min_additions", 3)),
        max_changed_lines=int(defaults.get("max_changed_lines", 400)),
        min_python_source_files=int(defaults.get("min_python_source_files", 1)),
        max_files=int(defaults.get("max_files", 20)),
        require_tests_changed_or_present=bool(
            defaults.get("require_tests_changed_or_present", True)
        ),
        require_ci_success=bool(defaults.get("require_ci_success", True)),
        repos=repos,
    )
