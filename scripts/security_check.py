"""Security check of dependencies, images and the repository (Step 10, `make security`).

1. pip-audit: every Python package the images install (the locked versions) against the
   Python Packaging Advisory Database / OSV.
2. Trivy (run from its Docker image, nothing installed):
   - the three production images: operating-system packages and Python packages with a known
     HIGH or CRITICAL vulnerability that has a fix;
   - the repository: secrets (passwords, keys) committed by mistake, and misconfigurations in
     the Dockerfiles and compose files.

Accepted exceptions (with their reason) live in `.trivyignore` and `security_pip_audit_ignore`
(app/core/config.py); docs/security.md explains each one. Reports: data/security/.

    uv run python scripts/security_check.py [--skip-images] [--skip-repo] [--skip-packages]

Exit 1 if anything not accepted was found.
"""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings, get_settings  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
# The groups the production images install (docker/Dockerfile): the app's own packages + `ui`.
EXPORTS = {
    "core": ["--no-default-groups"],
    "ui": ["--only-group", "ui"],
}


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True, **kw)


def pip_audit(s: Settings, out: Path) -> list[str]:
    problems = []
    for name, flags in EXPORTS.items():
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as req:
            exp = run(["uv", "export", "--frozen", "--no-hashes", "--no-emit-project",
                       "--no-header", "--no-annotate", *flags])  # fmt: skip
            if exp.returncode:
                return [f"uv export failed: {exp.stderr.strip()[:300]}"]
            # Linux builds of torch come from the PyTorch index (+cpu): audit the plain version.
            req.write("\n".join(line.split("+cpu")[0] for line in exp.stdout.splitlines()))
        cmd = ["uvx", "pip-audit", "--no-deps", "--disable-pip", "-r", req.name, "-f", "json",
               "--progress-spinner", "off"]  # fmt: skip
        for vuln_id in s.security_pip_audit_ignore:
            cmd += ["--ignore-vuln", vuln_id]
        res = run(cmd)
        Path(req.name).unlink(missing_ok=True)
        (out / f"pip-audit-{name}.json").write_text(res.stdout or "{}")
        try:
            deps = json.loads(res.stdout)["dependencies"]
        except (json.JSONDecodeError, KeyError):
            return [f"pip-audit ({name}) did not run: {res.stderr.strip()[-300:]}"]
        for dep in deps:
            for v in dep.get("vulns", []):
                fix = ", ".join(v.get("fix_versions") or []) or "no fix yet"
                problems.append(f"{dep['name']} {dep['version']}: {v['id']} (fixed in {fix})")
    return sorted(set(problems))


def trivy(s: Settings, args: list[str], report: Path) -> list[dict]:
    """Run Trivy from its image; the cache volume keeps its vulnerability database."""
    cmd = ["docker", "run", "--rm", "-v", "/var/run/docker.sock:/var/run/docker.sock",
           "-v", "trivy_cache:/root/.cache/trivy", "-v", f"{ROOT}:/src:ro", "-w", "/src",
           s.security_trivy_image, *args, "--format", "json", "--quiet"]  # fmt: skip
    res = run(cmd)
    if res.returncode not in (0, 1) or not res.stdout.strip():
        raise RuntimeError(f"trivy failed: {res.stderr.strip()[-500:]}")
    report.write_text(res.stdout)
    return json.loads(res.stdout).get("Results") or []


def image_findings(s: Settings, out: Path, version: str) -> list[str]:
    problems = []
    for image in s.security_images:
        ref = f"{image}:{version}"
        results = trivy(s, ["image", "--scanners", "vuln", "--severity", s.security_severity,
                            "--ignore-unfixed", "--ignorefile", "/src/.trivyignore", ref],
                        out / f"trivy-{image}.json")  # fmt: skip
        for r in results:
            for v in r.get("Vulnerabilities") or []:
                fixed = v.get("FixedVersion") or "?"
                pkg = f"{v['PkgName']} {v['InstalledVersion']}"
                problems.append(f"{image}: {pkg} {v['VulnerabilityID']} "
                                f"({v['Severity']}, fixed in {fixed})")  # fmt: skip
    return sorted(set(problems))


def repo_findings(s: Settings, out: Path) -> list[str]:
    results = trivy(s, ["fs", "--scanners", "secret,misconfig", "--severity", s.security_severity,
                        "--ignorefile", "/src/.trivyignore", "--skip-dirs", ".venv",
                        "--skip-dirs", "data", "--skip-dirs", "backups", "--skip-files", ".env",
                        "."], out / "trivy-repo.json")  # fmt: skip
    problems = []
    for r in results:
        for sec in r.get("Secrets") or []:
            problems.append(f"secret in {r['Target']}:{sec.get('StartLine')}: {sec['Title']}")
        for m in r.get("Misconfigurations") or []:
            problems.append(f"{r['Target']}: {m['ID']} {m['Title']} ({m['Severity']})")
    return sorted(set(problems))


def main() -> int:
    s = get_settings()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--skip-images", action="store_true")
    ap.add_argument("--skip-repo", action="store_true")
    ap.add_argument("--skip-packages", action="store_true")
    ap.add_argument("--version", default=s.app_version, help="image tag to scan")
    args = ap.parse_args()
    out = ROOT / s.security_report_dir
    out.mkdir(parents=True, exist_ok=True)

    sections = []
    if not args.skip_packages:
        sections.append(("Python packages (pip-audit)", pip_audit(s, out)))
    if not args.skip_images:
        sections.append((f"Images {args.version} (Trivy, {s.security_severity}, with a fix)",
                         image_findings(s, out, args.version)))  # fmt: skip
    if not args.skip_repo:
        sections.append(("Repository secrets and misconfigurations (Trivy)", repo_findings(s, out)))

    failed = False
    for title, problems in sections:
        mark = "OK" if not problems else f"{len(problems)} found"
        print(f"{title}: {mark}")
        for p in problems:
            print(f"  - {p}")
        failed |= bool(problems)
    print(f"Reports: {out.relative_to(ROOT)}/")
    print("FAIL" if failed else "PASS")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
