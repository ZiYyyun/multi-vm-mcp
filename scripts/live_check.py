"""Manual live check against real VMware / VirtualBox virtual machines.

Examples:
    python scripts/live_check.py --config .tmp-config.toml --vm win11-lab
    python scripts/live_check.py --config .tmp-config.toml --vm ubuntu-lab \
        --command "df -h" --wait 20

The script only performs read-only checks by default.  If --command is given, it
runs one harmless command in the guest (the caller supplies the command).
"""

from __future__ import annotations

import argparse
import asyncio
import json

from vm_mcp.errors import VMError
from vm_mcp.services.lab import LabService


async def _run(args: argparse.Namespace) -> dict:
    service = LabService(args.config)
    report: dict = {
        "ok": True,
        "config": str(service.config_path),
        "vm": args.vm,
        "checks": {},
    }
    try:
        status = await service.lab_status(args.vm)
        vms = status.get("vms", [])
        report["checks"]["status"] = vms[0] if vms else status

        if not args.skip_observe:
            observation = await service.observe(args.vm)
            report["checks"]["observe"] = {
                "width": observation.frame.width,
                "height": observation.frame.height,
                "bytes": len(observation.frame.data),
                "observation_id": observation.id,
            }

        if args.command:
            job = await service.guest_command(
                args.vm,
                args.command,
                timeout_sec=args.timeout,
                wait_sec=args.wait,
            )
            report["checks"]["command"] = {
                "job_id": job["job_id"],
                "state": job["state"],
                "exit_code": job["exit_code"],
                "stdout": job["stdout"][:2000],
                "stderr": job["stderr"][:2000],
            }
            if job["state"] != "succeeded":
                report["ok"] = False

        if not args.skip_snapshots:
            snapshots = await service.vm_action(args.vm, "snapshot_list")
            report["checks"]["snapshots"] = snapshots.get("snapshots", [])
    except VMError as exc:
        report["ok"] = False
        report["error"] = exc.to_dict()["error"]
    finally:
        await service.aclose()
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="multi-vm-mcp live check")
    parser.add_argument("--config", default=None, help="配置文件路径")
    parser.add_argument("--vm", required=True, help="虚拟机名称")
    parser.add_argument("--command", default=None, help="可选：执行一条 Guest 命令")
    parser.add_argument("--timeout", type=int, default=120, help="命令超时秒数")
    parser.add_argument("--wait", type=int, default=15, help="等待命令完成的秒数")
    parser.add_argument("--skip-observe", action="store_true", help="跳过截图检查")
    parser.add_argument("--skip-snapshots", action="store_true", help="跳过快照列表")
    args = parser.parse_args()

    report = asyncio.run(_run(args))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
