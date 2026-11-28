from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
import traceback
from pathlib import Path


def load_module(path: Path):
    name = "closure_test_" + path.stem
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("tests", nargs="+", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    sys.path.insert(0, str(Path.cwd()))

    started = time.perf_counter()
    results: list[dict[str, object]] = []
    for path in args.tests:
        module = load_module(path)
        for name in sorted(dir(module)):
            if not name.startswith("test_"):
                continue
            test = getattr(module, name)
            if not callable(test):
                continue
            test_started = time.perf_counter()
            try:
                test()
            except Exception:
                results.append(
                    {
                        "file": path.as_posix(),
                        "test": name,
                        "result": "FAIL",
                        "elapsed_s": round(time.perf_counter() - test_started, 6),
                        "traceback": traceback.format_exc(),
                    }
                )
            else:
                results.append(
                    {
                        "file": path.as_posix(),
                        "test": name,
                        "result": "PASS",
                        "elapsed_s": round(time.perf_counter() - test_started, 6),
                    }
                )

    passed = sum(item["result"] == "PASS" for item in results)
    report = {
        "schema": "R10-DIGITAL-CLOSURE-PYTHON-TESTS-001",
        "date": "2026-11-28",
        "runner": "plain Python test-function runner; tests use only zero-argument functions and native assertions",
        "counts": {
            "total": len(results),
            "passed": passed,
            "failed": len(results) - passed,
        },
        "elapsed_s": round(time.perf_counter() - started, 6),
        "tests": results,
        "result": "PASS" if passed == len(results) else "FAIL",
        "production_authority": "NOT_AUTHORIZED",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["counts"], ensure_ascii=False))
    return 0 if report["result"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
