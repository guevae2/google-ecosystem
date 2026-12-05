#!/usr/bin/env python3
"""Cross-platform one-command installer for google-ecosystem (uv sync + skills + MCP snippet)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

PACKAGES: tuple[str, ...] = (
    "ecosystem-init",
    "ecosystem-hub-mcp",
    "notebook-mcp-proxy",
)
OPTIONAL_PACKAGES: tuple[str, ...] = ("ecosystem-plugin-mcp",)


def default_repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def default_skills_dir() -> Path:
    return Path.home() / ".gemini" / "config" / "skills"


def default_plugins_dir() -> Path:
    return Path.home() / ".gemini" / "config" / "plugins"


def discover_managed_skills(repo_root: Path) -> list[Path]:
    """Return sorted `<repo_root>/skills/<name>` directories containing SKILL.md."""
    skills_root = repo_root.resolve() / "skills"
    if not skills_root.is_dir():
        return []
    found: list[Path] = []
    for entry in sorted(skills_root.iterdir(), key=lambda p: p.name):
        if entry.is_dir() and (entry / "SKILL.md").is_file():
            found.append(entry)
    return found


def sync_packages(
    repo_root: Path,
    *,
    dry_run: bool = False,
    runner: Any = subprocess.run,
    uv_bin: str | None = None,
) -> list[dict[str, Any]]:
    """Run `uv --directory <pkg> sync --python 3.12` across all standalone packages."""
    resolved_uv = uv_bin or shutil.which("uv")
    if not resolved_uv and not dry_run:
        raise RuntimeError(
            "Missing 'uv' executable on PATH. Install uv first (https://docs.astral.sh/uv/)."
        )
    uv_cmd = resolved_uv or "uv"

    results: list[dict[str, Any]] = []
    target_pkgs = list(PACKAGES) + [
        pkg for pkg in OPTIONAL_PACKAGES if (repo_root / pkg).is_dir()
    ]
    for pkg in target_pkgs:
        pkg_dir = (repo_root / pkg).resolve()
        if not pkg_dir.is_dir():
            raise RuntimeError(f"Expected package directory does not exist: {pkg_dir}")
        cmd = [uv_cmd, "--directory", str(pkg_dir), "sync", "--frozen", "--python", "3.12"]
        if not dry_run:
            runner(cmd, check=True)
        results.append({"package": pkg, "command": cmd, "dry_run": dry_run})
    return results


def _remove_existing_target(dst: Path) -> None:
    if dst.is_symlink() or dst.is_file():
        dst.unlink()
    elif dst.is_dir():
        shutil.rmtree(dst)


def install_skills(
    repo_root: Path,
    skills_dir: Path,
    *,
    copy_mode: bool = False,
    dry_run: bool = False,
) -> list[dict[str, str]]:
    """Symlink (or copy) managed Antigravity skills into skills_dir cleanly without nesting."""
    resolved_skills_dir = skills_dir.expanduser().resolve()
    skills_source_root = (repo_root / "skills").resolve()
    if resolved_skills_dir == skills_source_root:
        raise RuntimeError(
            "Target --skills-dir must not be the repository's own skills/ directory."
        )

    managed = discover_managed_skills(repo_root)
    if not managed:
        raise RuntimeError(f"No managed skills found under {repo_root / 'skills'}")

    if not dry_run:
        resolved_skills_dir.mkdir(parents=True, exist_ok=True)

    actions: list[dict[str, str]] = []
    for src_dir in managed:
        src_resolved = src_dir.resolve()
        if not src_resolved.is_relative_to(skills_source_root):
            raise RuntimeError(f"Refusing skill outside repository skills/: {src_resolved}")
        dst = resolved_skills_dir / src_dir.name
        if dst.parent.resolve() != resolved_skills_dir:
            raise RuntimeError(f"Refusing path outside skills directory: {dst}")
        if not dst.is_symlink() and dst.exists() and dst.resolve() == src_resolved:
            raise RuntimeError(
                f"Target skill path resolves to the source directory itself: {dst}"
            )

        if copy_mode:
            if not dry_run:
                _remove_existing_target(dst)
                shutil.copytree(src_resolved, dst)
            actions.append({"skill": src_dir.name, "mode": "copied", "target": str(dst)})
            continue

        already_linked = dst.is_symlink() and dst.resolve() == src_resolved
        if already_linked:
            actions.append({"skill": src_dir.name, "mode": "unchanged", "target": str(dst)})
            continue

        if dry_run:
            kind = "replace-dir-with-symlink" if (dst.exists() or dst.is_symlink()) else "symlink"
            actions.append({"skill": src_dir.name, "mode": kind, "target": str(dst)})
            continue

        # Remove any prior real directory or stale symlink first so POSIX never nests inside dst/.
        if dst.exists() or dst.is_symlink():
            _remove_existing_target(dst)

        try:
            os.symlink(str(src_resolved), str(dst), target_is_directory=True)
            actions.append({"skill": src_dir.name, "mode": "symlinked", "target": str(dst)})
        except OSError:
            shutil.copytree(src_resolved, dst)
            actions.append({"skill": src_dir.name, "mode": "copied-fallback", "target": str(dst)})

    return actions


def install_plugin(
    repo_root: Path,
    plugins_dir: Path,
    *,
    copy_mode: bool = False,
    dry_run: bool = False,
) -> dict[str, str]:
    """Install `plugin/google-ecosystem` into plugins_dir cleanly without touching config.json."""
    resolved_plugins_dir = plugins_dir.expanduser().resolve()
    plugin_source_root = (repo_root / "plugin").resolve()
    if resolved_plugins_dir == plugin_source_root:
        raise RuntimeError(
            "Target --plugins-dir must not be the repository's own plugin/ directory."
        )
    src_resolved = (plugin_source_root / "google-ecosystem").resolve()
    if not src_resolved.is_dir() or not (src_resolved / "plugin.json").is_file():
        raise RuntimeError(f"Plugin bundle missing under {src_resolved}")
    if not src_resolved.is_relative_to(plugin_source_root):
        raise RuntimeError(f"Refusing plugin outside repository plugin/: {src_resolved}")

    if not dry_run:
        resolved_plugins_dir.mkdir(parents=True, exist_ok=True)

    dst = resolved_plugins_dir / "google-ecosystem"
    if dst.parent.resolve() != resolved_plugins_dir:
        raise RuntimeError(f"Refusing path outside plugins directory: {dst}")
    if not dst.is_symlink() and dst.exists() and dst.resolve() == src_resolved:
        raise RuntimeError(f"Target plugin path resolves to source directory: {dst}")

    if copy_mode:
        if not dry_run:
            _remove_existing_target(dst)
            shutil.copytree(src_resolved, dst)
            (dst / ".source_repo").write_text(str(repo_root.resolve()) + "\n", encoding="utf-8")
        return {"plugin": "google-ecosystem", "mode": "copied", "target": str(dst)}

    if dst.is_symlink() and dst.resolve() == src_resolved:
        return {"plugin": "google-ecosystem", "mode": "unchanged", "target": str(dst)}

    if dry_run:
        kind = "replace-dir-with-symlink" if (dst.exists() or dst.is_symlink()) else "symlink"
        return {"plugin": "google-ecosystem", "mode": kind, "target": str(dst)}

    if dst.exists() or dst.is_symlink():
        _remove_existing_target(dst)

    try:
        os.symlink(str(src_resolved), str(dst), target_is_directory=True)
        return {"plugin": "google-ecosystem", "mode": "symlinked", "target": str(dst)}
    except OSError:
        shutil.copytree(src_resolved, dst)
        (dst / ".source_repo").write_text(str(repo_root.resolve()) + "\n", encoding="utf-8")
        return {"plugin": "google-ecosystem", "mode": "copied-fallback", "target": str(dst)}


def render_mcp_snippet(repo_root: Path) -> str:
    """Return the ready-to-paste `gemini-notebook` snippet for mcp_config.json."""
    proxy_dir = str((repo_root / "notebook-mcp-proxy").resolve())
    snippet = {
        "mcpServers": {
            "gemini-notebook": {
                "command": "uv",
                "args": [
                    "--directory",
                    proxy_dir,
                    "run",
                    "--python",
                    "3.12",
                    "notebook-mcp-proxy",
                ],
                "env": {
                    "NOTEBOOK_GCP_PROJECT": "<YOUR_GCP_PROJECT_ID>",
                },
            }
        }
    }
    return json.dumps(snippet, indent=2)


def install_auto_handoff(
    repo_root: Path,
    *,
    mode: str = "none",
    target: str = "antigravity-sidecar",
    config_dir: str | None = None,
    dry_run: bool = False,
    runner: Any = subprocess.run,
    uv_bin: str | None = None,
) -> dict[str, Any] | None:
    """Optionally render/install Mode 1 or Mode 2 Auto-Handoff schedule (`none` skips all writes)."""
    if mode == "none":
        return None
    if mode not in {"mode1", "mode2"}:
        raise RuntimeError(f"Unsupported --auto-handoff mode '{mode}'. Expected 'none', 'mode1', or 'mode2'.")
    wake = "review" if mode == "mode2" else "none"
    resolved_uv = uv_bin or shutil.which("uv") or "uv"
    hub_dir = (repo_root / "ecosystem-hub-mcp").resolve()
    cmd = [
        resolved_uv,
        "--directory",
        str(hub_dir),
        "run",
        "--frozen",
        "--python",
        "3.12",
        "handoff-sync",
        "render-schedule",
        "--target",
        target,
        "--wake",
        wake,
        "--install",
    ]
    if config_dir:
        cmd.extend(["--config-dir", config_dir])
    if dry_run:
        cmd.append("--dry-run")
    else:
        runner(cmd, check=True)
    return {
        "mode": mode,
        "wake": wake,
        "target": target,
        "command": cmd,
        "dry_run": dry_run,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="install.py",
        description="Sync Python environments and link Antigravity skills for google-ecosystem.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print actions without mutating disk.")
    parser.add_argument(
        "--copy",
        action="store_true",
        help="Copy skill folders instead of symlinking into ~/.gemini/config/skills/.",
    )
    parser.add_argument(
        "--skip-sync",
        action="store_true",
        help="Skip `uv sync` and install/update skills only.",
    )
    parser.add_argument(
        "--skills-dir",
        default=str(default_skills_dir()),
        help="Target Antigravity skills directory (default: ~/.gemini/config/skills).",
    )
    parser.add_argument(
        "--repo-root",
        default=str(default_repo_root()),
        help="Override google-ecosystem repository root.",
    )
    parser.add_argument(
        "--auto-handoff",
        default="none",
        choices=["none", "mode1", "mode2"],
        help="Opt-in Auto-Handoff schedule: none (default), mode1 (0-token sync), or mode2 (+ review-first wake).",
    )
    parser.add_argument(
        "--schedule-target",
        default="antigravity-sidecar",
        choices=["antigravity-sidecar", "systemd", "launchd", "windows-task"],
        help="Schedule target when --auto-handoff is mode1 or mode2 (default: antigravity-sidecar).",
    )
    parser.add_argument(
        "--config-dir",
        default=None,
        help="Optional target directory override when installing --auto-handoff.",
    )
    parser.add_argument(
        "--plugin",
        action="store_true",
        help="Install native Antigravity plugin bundle (`plugin/google-ecosystem`) into ~/.gemini/config/plugins/.",
    )
    parser.add_argument(
        "--plugins-dir",
        default=str(default_plugins_dir()),
        help="Target Antigravity plugins directory (default: ~/.gemini/config/plugins).",
    )
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).expanduser().resolve()
    skills_dir = Path(args.skills_dir).expanduser().resolve()
    plugins_dir = Path(args.plugins_dir).expanduser().resolve()

    try:
        if not args.skip_sync:
            sync_res = sync_packages(repo_root, dry_run=args.dry_run)
            for item in sync_res:
                prefix = "[dry-run] " if args.dry_run else ""
                print(f"{prefix}Synced {item['package']}: {' '.join(item['command'])}")

        skill_res = install_skills(
            repo_root,
            skills_dir,
            copy_mode=args.copy,
            dry_run=args.dry_run,
        )
        for item in skill_res:
            prefix = "[dry-run] " if args.dry_run else ""
            print(f"{prefix}Skill {item['skill']}: {item['mode']} -> {item['target']}")

        if args.plugin:
            plug_res = install_plugin(
                repo_root,
                plugins_dir,
                copy_mode=args.copy,
                dry_run=args.dry_run,
            )
            prefix = "[dry-run] " if args.dry_run else ""
            print(f"{prefix}Plugin {plug_res['plugin']}: {plug_res['mode']} -> {plug_res['target']}")

        auto_res = install_auto_handoff(
            repo_root,
            mode=args.auto_handoff,
            target=args.schedule_target,
            config_dir=args.config_dir,
            dry_run=args.dry_run,
        )
        if auto_res is not None:
            prefix = "[dry-run] " if args.dry_run else ""
            print(
                f"{prefix}Auto-Handoff ({auto_res['mode']}, wake={auto_res['wake']}): "
                + " ".join(auto_res["command"])
            )
    except (RuntimeError, subprocess.CalledProcessError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    web_skill_dir = (repo_root / "web-skills" / "ecosystem-planner").resolve()
    print("\n--- Optional next steps ---")
    print(f"1. Upload {web_skill_dir} once in Gemini Web App (Customize -> Skills).")
    print("2. Optional Auto-Handoff ($0, opt-in): run install.py --auto-handoff mode1 (quiet pull) or mode2 (+ review wake).")
    print("3. If using Gemini Notebook MCP, merge into ~/.gemini/config/mcp_config.json (or Antigravity mcp_config.json):")
    print(render_mcp_snippet(repo_root))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
