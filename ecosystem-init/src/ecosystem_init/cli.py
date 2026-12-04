"""CLI entry point for per-project ecosystem initialization and registry sync."""

from __future__ import annotations

import argparse
import json
import sys

from ecosystem_init.registry import (
    RegistryError,
    register_existing_project,
    scan_repos_into_registry,
)
from ecosystem_init.scaffolder import (
    EcosystemConfigError,
    VALID_HANDOFF_MODES,
    VALID_SCHEDULERS,
    init_from_inbox,
    init_project,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ecosystem-init",
        description="Initialize .ecosystem.json in a repo, scaffold Obsidian, or manage projects.json.",
    )
    parser.add_argument("--repo", default=".", help="Target repository directory (default: .)")
    parser.add_argument("--project", default=None, help="Human project name (e.g., 'Example App').")
    parser.add_argument("--tag", default=None, help="Unique 2-5 uppercase letter vault tag (e.g., EX).")
    parser.add_argument("--vault", default=None, help="Path to local Obsidian Vault root.")
    parser.add_argument("--vault-folder", default=None, help="Override Obsidian folder name.")
    parser.add_argument(
        "--no-obsidian",
        action="store_true",
        help="Use a plain local Markdown handoff folder (<repo>/.handoff by default) instead of Obsidian.",
    )
    parser.add_argument(
        "--handoff-dir",
        default=None,
        help="Optional custom plain handoff folder path (only with --no-obsidian; default: <repo>/.handoff).",
    )
    parser.add_argument(
        "--handoff-mode",
        default="1B",
        choices=sorted(VALID_HANDOFF_MODES),
        help="Planning handoff bridge mode (default: 1B).",
    )
    parser.add_argument("--handoff-bucket", default=None, help="Optional GCS bucket for 1A-cloudrun.")
    parser.add_argument(
        "--hub-repo",
        default=None,
        help="Optional private GitHub or Hugging Face hub repo (<owner>/<repo>) for 1A-github / 1A-hf.",
    )
    parser.add_argument("--drive-folder", default="AGY-Handoff", help="Drive folder for Path 1B.")
    parser.add_argument("--gcp-project", default=None, help="Optional GCP project ID.")
    parser.add_argument("--notebook-id", default=None, help="Optional research notebook resource ID.")
    parser.add_argument(
        "--scheduler",
        default="none",
        choices=sorted(VALID_SCHEDULERS),
        help="Hygiene scheduler preference (default: none).",
    )
    parser.add_argument("--registry", default=None, help="Override projects.json registry path.")
    parser.add_argument(
        "--from-inbox",
        default=None,
        help="Bootstrap a new project from a local _Inbox markdown plan file.",
    )
    parser.add_argument(
        "--scan-repos",
        default=None,
        help="Walk a workspace root for .ecosystem.json manifests and update projects.json.",
    )
    parser.add_argument(
        "--register-only",
        action="store_true",
        help="Register an existing repo + Obsidian folder in projects.json without creating or modifying any repo/vault files.",
    )
    parser.add_argument(
        "--alias",
        action="append",
        default=[],
        help="Optional additional project name alias(es) to map to the same tag in projects.json (repeatable).",
    )
    parser.add_argument("--force", action="store_true", help="Overwrite existing .ecosystem.json / scaffold.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    active_modes = [
        name
        for name, enabled in (
            ("--scan-repos", bool(args.scan_repos)),
            ("--from-inbox", bool(args.from_inbox)),
            ("--register-only", bool(args.register_only)),
        )
        if enabled
    ]
    if len(active_modes) > 1:
        parser.error(f"Cannot combine mutually exclusive modes: {', '.join(active_modes)}.")
    if args.alias and not args.register_only:
        parser.error("--alias is only supported with --register-only.")
    if args.no_obsidian and (args.vault or args.vault_folder):
        parser.error("--no-obsidian cannot be combined with --vault or --vault-folder.")
    if args.handoff_dir and not args.no_obsidian:
        parser.error("--handoff-dir requires --no-obsidian.")

    try:
        if args.scan_repos:
            scan_res = scan_repos_into_registry(args.scan_repos, registry_path=args.registry)
            if args.json:
                print(json.dumps(scan_res, indent=2))
            else:
                print(f"Registry: {scan_res['registry_path']}")
                print(f"Registered {len(scan_res['registered'])} project(s): {', '.join(scan_res['registered'])}")
            return 0

        if args.from_inbox:
            if not args.no_obsidian and (not args.tag or not args.vault):
                parser.error("--from-inbox requires --tag and --vault (or pass --no-obsidian).")
            boot_res = init_from_inbox(
                args.from_inbox,
                repo_dir=args.repo,
                tag=args.tag,
                vault_root=args.vault,
                project_name=args.project,
                vault_project_folder=args.vault_folder,
                no_obsidian=args.no_obsidian,
                handoff_dir=args.handoff_dir,
                handoff_mode=args.handoff_mode,
                handoff_bucket=args.handoff_bucket,
                hub_repo=args.hub_repo,
                drive_handoff_folder=args.drive_folder,
                gcp_project_id=args.gcp_project,
                notebook_id=args.notebook_id,
                hygiene_scheduler=args.scheduler,
                force=args.force,
                registry_path=args.registry,
            )
            if args.json:
                print(json.dumps(boot_res, indent=2))
            else:
                print(f"Manifest: {boot_res['init']['manifest_path']}")
                print(f"Promoted plan: {boot_res['promoted_plan']}")
            return 0

        if args.no_obsidian:
            if not args.project:
                parser.error("--project is required with --no-obsidian.")
        elif not args.project or not args.tag or not args.vault:
            parser.error(
                "--project, --tag, and --vault are required (unless using --scan-repos, --from-inbox, or --no-obsidian)."
            )

        if args.register_only:
            explicit_mode = args.handoff_mode if (args.hub_repo or args.handoff_mode != "1B") else None
            reg_res = register_existing_project(
                project_name=args.project,
                tag=args.tag,
                repo_dir=args.repo,
                vault_root=args.vault,
                vault_project_folder=args.vault_folder,
                no_obsidian=args.no_obsidian,
                handoff_dir=args.handoff_dir,
                aliases=args.alias,
                handoff_mode=explicit_mode,
                hub_repo=args.hub_repo,
                notebook_id=args.notebook_id,
                registry_path=args.registry,
            )
            if args.json:
                print(json.dumps(reg_res, indent=2))
            else:
                print(f"Registry: {reg_res['registry_path']}")
                print(
                    f"Registered {len(reg_res['registered_slugs'])} slug(s) for tag {reg_res['tag']}: "
                    + ", ".join(reg_res["registered_slugs"])
                )
            return 0

        result = init_project(
            repo_dir=args.repo,
            project_name=args.project,
            tag=args.tag,
            vault_root=args.vault,
            vault_project_folder=args.vault_folder,
            no_obsidian=args.no_obsidian,
            handoff_dir=args.handoff_dir,
            handoff_mode=args.handoff_mode,
            handoff_bucket=args.handoff_bucket,
            hub_repo=args.hub_repo,
            drive_handoff_folder=args.drive_folder,
            gcp_project_id=args.gcp_project,
            notebook_id=args.notebook_id,
            hygiene_scheduler=args.scheduler,
            force=args.force,
            registry_path=args.registry,
        )
    except (EcosystemConfigError, RegistryError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print(f"Manifest: {result.manifest_path}")
        if result.vault_project_dir is not None:
            print(f"Vault folder: {result.vault_project_dir}")
        else:
            print(f"Handoff dir: {result.handoff_dir}")
        print(f"Created {len(result.created_files)} files cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
