"""Deployment config generation for hosting the rating tool on a VPS.

`rbench init-service` uses this module to render a systemd unit file and a
Caddyfile (reverse proxy + automatic TLS) from a few parameters. The generated
files are written to a directory the user chooses; this module never touches
system locations — installing the files is a manual, documented step (HOSTING.md)
so the user stays in control of anything requiring sudo.

Partly AI-generated.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

# systemd unit. `Restart=on-failure` + `enable` give crash/reboot auto-restart.
SERVICE_TEMPLATE = """\
[Unit]
Description=rBench rating tool
After=network.target

[Service]
Type=simple
User={user}
WorkingDirectory={workdir}
Environment=RBENCH_RATING_TOOL_BENCHMARK_DIR={benchmark_dir}
ExecStart={rbench_bin} serve --host {host} --port {port}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
"""

# Caddy auto-provisions and renews TLS certificates for the domain and reverse
# proxies to the loopback app. The app has its own password login (enforced by
# `rbench serve`), so no Caddy-level basic_auth is needed.
CADDYFILE_TEMPLATE = """\
{domain} {{
    reverse_proxy {host}:{port}
}}
"""


@dataclass
class DeployConfig:
    domain: str
    workdir: str
    user: str
    host: str
    port: int
    rbench_bin: str
    # Where the benchmark/ tree (unrated/ + rated/) lives.
    benchmark_dir: str

    def service_text(self) -> str:
        return SERVICE_TEMPLATE.format(
            user=self.user,
            workdir=self.workdir,
            host=self.host,
            port=self.port,
            rbench_bin=self.rbench_bin,
            benchmark_dir=self.benchmark_dir,
        )

    def caddyfile_text(self) -> str:
        return CADDYFILE_TEMPLATE.format(
            domain=self.domain,
            host=self.host,
            port=self.port,
        )


def write_configs(config: DeployConfig, output_dir: Path) -> tuple[Path, Path]:
    """Write rbench.service and Caddyfile into ``output_dir``; return both paths."""
    output_dir.mkdir(parents=True, exist_ok=True)
    service_path = output_dir / "rbench.service"
    caddyfile_path = output_dir / "Caddyfile"
    service_path.write_text(config.service_text(), encoding="utf-8")
    caddyfile_path.write_text(config.caddyfile_text(), encoding="utf-8")
    return service_path, caddyfile_path
