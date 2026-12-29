"""Download, run, and ratchet the pinned SpacemanDMM dreamchecker for any BYOND project.

Works standalone, as a git submodule (direct or nested), or via action.yml.
No BYOND installation or third-party Python packages are required.

Examples:
    python3 dreamchecker_lint.py lint --mode zero
    python3 dreamchecker_lint.py lint --baseline tools/lint/dreamchecker_baseline.json --max-errors 0
    python3 dreamchecker_lint.py download --output .ci/lint/dreamchecker
    python3 dreamchecker_lint.py run --binary .ci/lint/dreamchecker --output .ci/lint
    python3 dreamchecker_lint.py check --receipt .ci/lint/dreamchecker.json --baseline tools/lint/dreamchecker_baseline.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
PIN = TOOL_DIR / "dreamchecker.json"
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
LOCATION = re.compile(r"^(?P<path>.+?), line (?P<line>\d+), column (?P<column>\d+):\s*$")
DIAGNOSTIC = re.compile(r"^(?P<severity>error|warning|hint|info|note): (?P<message>.*)$")
SUMMARY = re.compile(r"^Found (\d+) diagnostics?", re.MULTILINE)
NUMBERS = re.compile(r"\d+")
TOML_ENV = re.compile(r'^\s*environment\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)
SEVERITIES = ("error", "warning", "hint", "info", "note")


def load_pin(path: Path | str = PIN) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def platform_key() -> str:
    return "windows" if os.name == "nt" else "linux"


def sha256_of(path: Path | str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify(path: Path | str, binding: dict) -> str:
    size = Path(path).stat().st_size
    if size != binding["bytes"]:
        raise ValueError(f'dreamchecker size {size} does not match pinned {binding["bytes"]}')
    digest = sha256_of(path)
    if digest != binding["sha256"]:
        raise ValueError(f'dreamchecker sha256 {digest} does not match pinned {binding["sha256"]}')
    return digest


def download(output: Path | str, platform: str | None = None, pin: dict | None = None,
             pin_path: Path | str = PIN, opener=urllib.request.urlopen) -> Path:
    pin_data = pin or load_pin(pin_path)
    binding = pin_data[platform or platform_key()]
    out_path = Path(output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.is_file():
        try:
            verify(out_path, binding)
            return out_path
        except ValueError:
            out_path.unlink()
    with opener(binding["url"], timeout=60) as response, open(out_path, "wb") as handle:
        for chunk in iter(lambda: response.read(1 << 20), b""):
            handle.write(chunk)
    verify(out_path, binding)
    if os.name != "nt":
        out_path.chmod(0o755)
    return out_path


def detect_environment(root: Path | str) -> str:
    """Resolve the .dme file from SpacemanDMM.toml or a unique root *.dme."""
    root_path = Path(root)
    toml_path = root_path / "SpacemanDMM.toml"
    if toml_path.is_file():
        match = TOML_ENV.search(toml_path.read_text(encoding="utf-8", errors="replace"))
        if match:
            return match.group(1)
    dmes = sorted(p.name for p in root_path.glob("*.dme") if p.is_file())
    if len(dmes) == 1:
        return dmes[0]
    if not dmes:
        raise ValueError(f"No .dme file found in {root_path}; pass --environment explicitly")
    raise ValueError(f"Multiple .dme files in {root_path} ({', '.join(dmes)}); pass --environment or set environment in SpacemanDMM.toml")


def normalise_message(message: str) -> str:
    """Strip numbers so one baseline row covers one rule."""
    return NUMBERS.sub("N", message).strip()


def parse(text: str) -> tuple[list[dict], int | None]:
    """Parse dreamchecker output into diagnostics and the reported total."""
    diagnostics: list[dict] = []
    location: dict | None = None
    total: int | None = None
    for raw in text.splitlines():
        line = ANSI.sub("", raw).rstrip()
        found = LOCATION.match(line)
        if found:
            location = dict(
                path=found["path"].replace("\\", "/"),
                line=int(found["line"]),
                column=int(found["column"]),
            )
            continue
        found = DIAGNOSTIC.match(line)
        if found and location:
            diagnostics.append(
                dict(
                    location,
                    severity=found["severity"],
                    message=found["message"],
                    category=normalise_message(found["message"]),
                )
            )
            continue
        found = SUMMARY.match(line)
        if found:
            total = int(found.group(1))
    return diagnostics, total


def summarise(diagnostics: list[dict]) -> dict:
    by_severity = {severity: 0 for severity in SEVERITIES}
    by_category: dict[str, int] = {}
    by_file: dict[str, int] = {}
    for row in diagnostics:
        by_severity[row["severity"]] = by_severity.get(row["severity"], 0) + 1
        key = f"{row['severity']}: {row['category']}"
        by_category[key] = by_category.get(key, 0) + 1
        by_file[row["path"]] = by_file.get(row["path"], 0) + 1
    return dict(
        total=len(diagnostics),
        by_severity=by_severity,
        by_category=dict(sorted(by_category.items(), key=lambda item: (-item[1], item[0]))),
        by_file=dict(sorted(by_file.items(), key=lambda item: (-item[1], item[0]))),
    )


def run(binary: Path | str, output: Path | str, environment: str | None = None,
        cwd: Path | str | None = None, runner=subprocess.run,
        pin_path: Path | str = PIN, timeout: int = 900) -> dict:
    root_path = Path(cwd) if cwd is not None else Path.cwd()
    env_file = environment or detect_environment(root_path)
    out_dir = Path(output)
    out_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    result = runner(
        [str(binary), "-e", env_file],
        cwd=str(root_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    elapsed = round(time.monotonic() - started, 2)
    text = result.stdout + ("\n" + result.stderr if result.stderr else "")
    (out_dir / "dreamchecker.log").write_text(ANSI.sub("", text), encoding="utf-8")
    diagnostics, total = parse(text)
    receipt = dict(
        schema=1,
        kind="dreamchecker",
        release=load_pin(pin_path)["release"],
        environment=env_file,
        exit_code=result.returncode,
        seconds=elapsed,
        reported_total=total,
        parsed_total=len(diagnostics),
        summary=summarise(diagnostics),
        diagnostics=diagnostics,
    )
    if total is not None and total != len(diagnostics):
        receipt["parse_warning"] = f"dreamchecker reported {total} diagnostics but {len(diagnostics)} were parsed"
    (out_dir / "dreamchecker.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt


def load_baseline(path: Path | str | None) -> dict | None:
    if path is None or not Path(path).is_file():
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


def compare(summary: dict, baseline: dict | None) -> tuple[list[tuple[str, int, int]], list[tuple[str, int, int]]]:
    """Return (regressions, improvements) as lists of (category, allowed, now)."""
    allowed_rows = baseline["by_category"] if baseline else {}
    regressions = []
    improvements = []
    for category, count in summary["by_category"].items():
        allowed = allowed_rows.get(category, 0)
        if count > allowed:
            regressions.append((category, allowed, count))
        elif count < allowed:
            improvements.append((category, allowed, count))
    for category, allowed in allowed_rows.items():
        if category not in summary["by_category"]:
            improvements.append((category, allowed, 0))
    return regressions, improvements


def write_baseline(receipt: dict, path: Path | str, head: str | None = None,
                   note: str | None = None) -> dict:
    payload = dict(
        schema=1,
        release=receipt["release"],
        environment=receipt["environment"],
        head=head,
        total=receipt["summary"]["total"],
        by_severity=receipt["summary"]["by_severity"],
        by_category=receipt["summary"]["by_category"],
        note=note or (
            "Counts per dreamchecker message with numbers replaced by N. A count may only fall; "
            "regenerate with dreamchecker_lint.py check --receipt <receipt> --baseline <baseline> --write."
        ),
    )
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


def check(receipt: dict, baseline_path: Path | str | None = None, write: bool = False,
          head: str | None = None, out=print, mode: str = "ratchet",
          max_errors: int | None = None, note: str | None = None) -> int:
    summary = receipt["summary"]
    counts = ", ".join(f"{k}={v}" for k, v in summary["by_severity"].items() if v)
    out(f"dreamchecker {receipt['release']}: {summary['total']} diagnostics" + (f" {counts}" if counts else ""))
    if receipt.get("parse_warning"):
        out("WARNING: " + receipt["parse_warning"])

    if mode == "zero":
        exit_code = receipt.get("exit_code")
        reported = receipt.get("reported_total")
        if (exit_code not in (None, 0)) or summary["total"] != 0 or (reported is not None and reported != 0):
            for row in receipt["diagnostics"]:
                out(f"  {row['path']}:{row['line']}:{row['column']}: {row['severity']}: {row['message']}")
            out(f"dreamchecker failed zero-diagnostics check (exit={exit_code}, total={summary['total']})")
            return 1
        out("dreamchecker passed with 0 diagnostics")
        return 0

    baseline = load_baseline(baseline_path)
    regressions, improvements = compare(summary, baseline)
    if write:
        if baseline_path is None:
            raise ValueError("--baseline is required with --write")
        write_baseline(receipt, baseline_path, head, note=note)
        out(f"Wrote {baseline_path}")
        return 0

    failed = False
    if max_errors is not None:
        err_count = summary["by_severity"].get("error", 0)
        if err_count > max_errors:
            out(f"ERROR CAP EXCEEDED: {err_count} error diagnostic(s) (max allowed {max_errors})")
            for row in receipt["diagnostics"]:
                if row["severity"] == "error":
                    out(f"    {row['path']}:{row['line']}:{row['column']}: {row['message']}")
            failed = True

    if baseline is None:
        out("No baseline recorded; reporting only. Commit one with --write from a trusted run.")
        for category, count in list(summary["by_category"].items())[:40]:
            out(f"  {count:5d}  {category}")
        return 1 if failed else 0

    for category, allowed, now in regressions:
        out(f"REGRESSION {category}: {now} (baseline {allowed})")
        for row in receipt["diagnostics"]:
            if f"{row['severity']}: {row['category']}" == category:
                out(f"    {row['path']}:{row['line']}:{row['column']}: {row['message']}")
    for category, allowed, now in improvements:
        out(f"improved {category}: {now} (baseline {allowed})")
    if improvements:
        out(f"{len(improvements)} baseline row(s) can be lowered: rerun check with --write to record it")
    if regressions:
        out(f"{len(regressions)} dreamchecker regression(s) against the baseline")
        return 1
    if failed:
        return 1
    out("No new dreamchecker diagnostics against the baseline")
    return 0


def lint(output: Path | str, root: Path | str | None = None, environment: str | None = None,
         binary: Path | str | None = None, mode: str | None = None,
         baseline: Path | str | None = None, max_errors: int | None = None,
         write: bool = False, head: str | None = None, pin_path: Path | str = PIN,
         timeout: int = 900, runner=subprocess.run, opener=urllib.request.urlopen, out=print) -> int:
    root_path = Path(root) if root is not None else Path.cwd()
    out_dir = Path(output)
    exe_name = "dreamchecker.exe" if platform_key() == "windows" else "dreamchecker"
    bin_path = Path(binary) if binary else download(out_dir / exe_name, pin_path=pin_path, opener=opener)
    receipt = run(bin_path, out_dir, environment=environment, cwd=root_path, runner=runner,
                  pin_path=pin_path, timeout=timeout)
    resolved_mode = mode or ("ratchet" if baseline else "zero")
    return check(receipt, baseline_path=baseline, write=write, head=head, out=out,
                 mode=resolved_mode, max_errors=max_errors)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    fetch = sub.add_parser("download", help="download and verify the pinned binary")
    fetch.add_argument("--output", required=True)
    fetch.add_argument("--platform", choices=("linux", "windows"))
    fetch.add_argument("--pin", default=str(PIN))

    execute = sub.add_parser("run", help="run dreamchecker and write a receipt")
    execute.add_argument("--binary", required=True)
    execute.add_argument("--output", required=True)
    execute.add_argument("--environment")
    execute.add_argument("--root", default=str(Path.cwd()))
    execute.add_argument("--pin", default=str(PIN))
    execute.add_argument("--timeout", type=int, default=900)

    verdict = sub.add_parser("check", help="compare a receipt with zero-mode or a baseline")
    verdict.add_argument("--receipt", required=True)
    verdict.add_argument("--mode", choices=("ratchet", "zero"), default="ratchet")
    verdict.add_argument("--baseline")
    verdict.add_argument("--max-errors", type=int)
    verdict.add_argument("--write", action="store_true")
    verdict.add_argument("--head", default=os.environ.get("GITHUB_SHA"))

    parse_log = sub.add_parser("parse", help="turn a saved dreamchecker log into a receipt")
    parse_log.add_argument("--log", required=True)
    parse_log.add_argument("--output", required=True)
    parse_log.add_argument("--environment", default="")
    parse_log.add_argument("--pin", default=str(PIN))

    oneshot = sub.add_parser("lint", help="download, run, and check in one step")
    oneshot.add_argument("--binary")
    oneshot.add_argument("--output", default=".ci/lint")
    oneshot.add_argument("--environment")
    oneshot.add_argument("--root", default=str(Path.cwd()))
    oneshot.add_argument("--mode", choices=("zero", "ratchet"))
    oneshot.add_argument("--baseline")
    oneshot.add_argument("--max-errors", type=int)
    oneshot.add_argument("--write", action="store_true")
    oneshot.add_argument("--head", default=os.environ.get("GITHUB_SHA"))
    oneshot.add_argument("--pin", default=str(PIN))
    oneshot.add_argument("--timeout", type=int, default=900)

    args = parser.parse_args(argv)
    if args.command == "download":
        path = download(args.output, args.platform, pin_path=args.pin)
        print(f"dreamchecker verified at {path}")
        return 0
    if args.command == "run":
        receipt = run(args.binary, args.output, environment=args.environment, cwd=args.root,
                      pin_path=args.pin, timeout=args.timeout)
        print(f"dreamchecker exit {receipt['exit_code']} in {receipt['seconds']} s, "
              f"{receipt['summary']['total']} diagnostics")
        return 0
    if args.command == "parse":
        text = Path(args.log).read_text(encoding="utf-8", errors="replace")
        diagnostics, total = parse(text)
        receipt = dict(
            schema=1,
            kind="dreamchecker",
            release=load_pin(args.pin)["release"],
            environment=args.environment,
            exit_code=None,
            seconds=None,
            reported_total=total,
            parsed_total=len(diagnostics),
            summary=summarise(diagnostics),
            diagnostics=diagnostics,
        )
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        print(f"{len(diagnostics)} diagnostics parsed (reported {total})")
        return 0
    if args.command == "lint":
        return lint(
            output=args.output,
            root=args.root,
            environment=args.environment,
            binary=args.binary,
            mode=args.mode,
            baseline=args.baseline,
            max_errors=args.max_errors,
            write=args.write,
            head=args.head,
            pin_path=args.pin,
            timeout=args.timeout,
        )
    receipt = json.loads(Path(args.receipt).read_text(encoding="utf-8"))
    return check(
        receipt,
        baseline_path=Path(args.baseline) if args.baseline else None,
        write=args.write,
        head=args.head,
        mode=args.mode,
        max_errors=args.max_errors,
    )


if __name__ == "__main__":
    sys.exit(main())
