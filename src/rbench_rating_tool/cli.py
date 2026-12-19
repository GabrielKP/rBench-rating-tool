"""Command-line interface: ``rbench serve``, ``rbench users ...``, ``rbench init-service``.

Adapted from the narRaters CLI, keeping only what the benchmark rating tool needs.
Partly AI-generated.
"""

from __future__ import annotations

import argparse
import getpass
import os
import shutil
import sys
from pathlib import Path

from rbench_rating_tool import __version__, accounts
from rbench_rating_tool.deploy import DeployConfig, write_configs


def cmd_serve(args: argparse.Namespace) -> int:
    """Launch the rating web UI. Partly AI-generated."""
    # The server module reads these at import time, so set them first.
    if args.benchmark_dir:
        os.environ["RBENCH_RATING_TOOL_BENCHMARK_DIR"] = str(Path(args.benchmark_dir).expanduser().resolve())
    from rbench_rating_tool import server

    if args.host not in ("127.0.0.1", "localhost"):
        print(
            f"⚠️  Binding to {args.host} — the web UI will be reachable from other "
            "machines on this network. Only do this on a trusted network.",
            file=sys.stderr,
        )
    print(f"Benchmark data dir: {server.BENCHMARK_DIR}")
    if not server.BENCHMARK_UNRATED_DIR.is_dir():
        print(
            f"Note: {server.BENCHMARK_UNRATED_DIR} does not exist, so there is nothing to rate. "
            "Start from the folder that contains benchmark/, or pass --benchmark-dir.",
            file=sys.stderr,
        )

    if not accounts.load_users():
        print(
            "⚠️  Login is on but no accounts exist yet. Create one with:\n"
            "       rbench users add <name>",
            file=sys.stderr,
        )
    # Waitress (a real WSGI server) instead of Flask's dev server; meant to
    # sit behind a TLS-terminating reverse proxy when hosted (see HOSTING.md).
    from waitress import serve as waitress_serve

    print(f"rBench rating tool (waitress) serving on http://{args.host}:{args.port} — proxy TLS in front of this when hosting.")
    waitress_serve(server.app, host=args.host, port=args.port, threads=8)
    return 0


def cmd_init_service(args: argparse.Namespace) -> int:
    """Generate a systemd unit + Caddyfile for hosting on a VPS. Partly AI-generated."""
    workdir = Path(args.workdir).expanduser().resolve() if args.workdir else Path.cwd().resolve()
    # Default the output to the workspace: init-service is typically run as the
    # service user, whose cwd may not be writable.
    output_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else workdir
    benchmark_dir = (
        Path(args.benchmark_dir).expanduser().resolve() if args.benchmark_dir else workdir / "benchmark"
    )
    rbench_bin = args.rbench_bin or str(Path(sys.executable).with_name("rbench"))
    if not Path(rbench_bin).exists():
        rbench_bin = shutil.which("rbench") or "rbench"

    # Scaffold the exchange dirs (owned by the service user, no sudo needed).
    # Cross-user rsync permissions are a documented sudo step in HOSTING.md.
    for d in (benchmark_dir / "unrated", benchmark_dir / "rated"):
        d.mkdir(parents=True, exist_ok=True)

    config = DeployConfig(
        domain=args.domain,
        workdir=str(workdir),
        user=args.user or getpass.getuser(),
        host=args.host,
        port=args.port,
        rbench_bin=rbench_bin,
        benchmark_dir=str(benchmark_dir),
    )
    service_path, caddyfile_path = write_configs(config, output_dir)

    print(f"Wrote {service_path}")
    print(f"Wrote {caddyfile_path}")
    print(f"Benchmark data dir: {benchmark_dir} (rsync inputs into unrated/, pull results from rated/)")
    print()
    print("Next steps (run on the VPS):")
    print("  1. Install the systemd service:")
    print(f"       sudo cp {service_path} /etc/systemd/system/rbench.service")
    print("       sudo systemctl daemon-reload")
    print("       sudo systemctl enable --now rbench")
    print("  2. Install the Caddy config (path varies by distro):")
    print(f"       sudo cp {caddyfile_path} /etc/caddy/Caddyfile   # or import it from your main Caddyfile")
    print("       sudo systemctl reload caddy")
    print(f"  3. Point a DNS A record for {args.domain} at this server, then browse https://{args.domain}/")
    print()
    print(f"Create the admin and rater accounts first: {rbench_bin} users add admin")
    print("See HOSTING.md for the full walkthrough.")
    return 0


def cmd_users(args: argparse.Namespace) -> int:
    """Manage login accounts and which pass each rater is locked to."""
    action = args.users_action

    if action == "list":
        names = accounts.list_users()
        if not names:
            print("No accounts yet. Create one with: rbench users add <name>")
        for name in names:
            print(name)
        return 0

    if action == "remove":
        if not accounts.remove_user(args.username):
            print(f"rbench: no such user: {args.username}", file=sys.stderr)
            return 1
        print(f"Removed user '{args.username}' ({accounts.users_file()})")
        return 0

    # Pass switching is independent of login accounts so it also works for
    # local (no-login) raters identified by their OS username.
    if action in ("second-pass", "first-pass"):
        pass_no = 2 if action == "second-pass" else 1
        if not accounts.user_exists(args.username):
            print(
                f"Note: no login account named '{args.username}' exists; the "
                f"setting applies to any rater using that name.",
                file=sys.stderr,
            )
        if not accounts.set_benchmark_pass(args.username, pass_no):
            print("rbench: failed to write benchmark passes file.", file=sys.stderr)
            return 1
        which = "second" if pass_no == 2 else "first"
        print(f"Rater '{args.username}' is now locked to the {which} pass ({accounts.passes_file()})")
        return 0

    # Usernames double as rated/ directory names + filename prefixes, so they
    # must be filesystem/regex-safe.
    if action == "add" and not accounts.is_safe_username(args.username):
        print(
            f"rbench: invalid username {args.username!r}. Use only letters, "
            f"numbers, or underscore (no spaces, dots, or slashes).",
            file=sys.stderr,
        )
        return 1
    if action == "add" and accounts.user_exists(args.username):
        print(f"rbench: user '{args.username}' already exists "
              f"(use 'rbench users passwd {args.username}' to change the password).",
              file=sys.stderr)
        return 1
    if action == "passwd" and not accounts.user_exists(args.username):
        print(f"rbench: no such user: {args.username}", file=sys.stderr)
        return 1

    password = getpass.getpass("Password: ")
    if not password.strip():
        print("rbench: password cannot be empty.", file=sys.stderr)
        return 1
    if getpass.getpass("Confirm password: ") != password:
        print("rbench: passwords did not match.", file=sys.stderr)
        return 1

    if action == "add":
        ok = accounts.add_user(args.username, password)
        verb = "Created"
    else:  # passwd
        ok = accounts.set_password(args.username, password)
        verb = "Updated password for"
    if not ok:
        print("rbench: failed to write users file.", file=sys.stderr)
        return 1
    print(f"{verb} user '{args.username}' ({accounts.users_file()})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Argument parser for the ``rbench`` command. Partly AI-generated."""
    parser = argparse.ArgumentParser(
        prog="rbench",
        description="rBench rating tool: two-pass web UI for rating recall-to-story matches. "
        "Adapted from narRaters (https://github.com/xianNeuro/narRaters).",
    )
    parser.add_argument("-V", "--version", action="version", version=f"rbench-rating-tool {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>", required=True)

    p_serve = sub.add_parser("serve", help="Launch the rating web UI.")
    p_serve.add_argument("--benchmark-dir", default=None,
                         help="Folder holding unrated/ and rated/ (default: ./benchmark).")
    p_serve.add_argument("--host", default="127.0.0.1",
                         help="Bind address (default: 127.0.0.1). Pass 0.0.0.0 for LAN access — only on a trusted network.")
    p_serve.add_argument("--port", type=int, default=5000, help="Bind port (default: 5000).")
    # Serving is always in production mode (login + Waitress). These flags are
    # accepted and ignored so existing systemd units keep starting.
    p_serve.add_argument("--production", action="store_true", help=argparse.SUPPRESS)
    p_serve.add_argument("--no-browser", action="store_true", help=argparse.SUPPRESS)
    p_serve.set_defaults(func=cmd_serve)

    p_init = sub.add_parser("init-service",
                            help="Generate a systemd unit + Caddyfile for hosting on a VPS (see HOSTING.md).")
    p_init.add_argument("--domain", required=True, help="Public domain name to serve (e.g. rbench.example.com).")
    p_init.add_argument("--workdir", default=None, help="Service working directory (default: current directory).")
    p_init.add_argument("--user", default=None, help="System user the service runs as (default: current login user).")
    p_init.add_argument("--host", default="127.0.0.1", help="Loopback bind address for the app (default: 127.0.0.1).")
    p_init.add_argument("--port", type=int, default=5000, help="Port the app binds to behind the proxy (default: 5000).")
    p_init.add_argument("--rbench-bin", default=None,
                        help="Path to the 'rbench' executable used in ExecStart (default: next to the running interpreter).")
    p_init.add_argument("--output-dir", default=None, help="Where to write rbench.service and Caddyfile (default: --workdir).")
    p_init.add_argument("--benchmark-dir", default=None,
                        help="Folder holding unrated/ (rsync in) and rated/ (rsync out) (default: <workdir>/benchmark).")
    p_init.set_defaults(func=cmd_init_service)

    p_users = sub.add_parser("users", help="Manage login accounts (enforced by 'rbench serve').")
    users_sub = p_users.add_subparsers(dest="users_action", metavar="<action>", required=True)
    users_sub.add_parser("add", help="Create an account (prompts for a password).").add_argument("username")
    users_sub.add_parser("passwd", help="Change an account's password.").add_argument("username")
    users_sub.add_parser("remove", help="Delete an account (rated files are kept).").add_argument("username")
    users_sub.add_parser("list", help="List existing accounts.")
    users_sub.add_parser("second-pass",
                         help="Lock a rater to the second (rating) pass.").add_argument("username")
    users_sub.add_parser("first-pass",
                         help="Lock a rater to the first (matching) pass (the default).").add_argument("username")
    p_users.set_defaults(func=cmd_users)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
