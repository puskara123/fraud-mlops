"""C6/C7: promote the challenger to champion, or discard it. Run by Jenkins; never runs git.

    python -m ml.promote --mode challenger --es-url http://localhost:9200
    python -m ml.promote --mode discard --es-url http://localhost:9200

challenger: policy/policy.yaml gets the challenger's thresholds and model_version, version + 1
            (validated); then current.txt = challenger and challenger.txt is emptied.
discard:    challenger.txt is emptied.
Exit codes: 0 done, 2 error (for example no challenger to promote).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ml import bundle, es, policy_file

REPO_ROOT = Path(__file__).resolve().parent.parent


def run(
    mode: str, es_url: str | None = None, service: str = "fraud-retrain", repo_root: Path = REPO_ROOT
) -> int:
    models_dir = Path(repo_root) / "ml" / "models"
    challenger = bundle.read_pointer("challenger", models_dir)

    if mode == "discard":
        if challenger is None:
            print("nothing to discard: challenger.txt is already empty")
            return 0
        bundle.write_pointer("challenger", None, models_dir=models_dir)
        es.emit_lifecycle(es_url, service, "discarded", challenger, f"challenger {challenger} discarded")
        print(f"discarded {challenger}")
        return 0

    if challenger is None:
        print("error: challenger.txt is empty; nothing to promote", file=sys.stderr)
        return 2
    try:
        _, metadata = bundle.read(challenger, models_dir)
        th = metadata["recommended_thresholds"]
        previous = bundle.read_pointer("current", models_dir)
        policy_version = policy_file.set_thresholds(
            challenger, th["review"], th["decline"], path=Path(repo_root) / "policy" / "policy.yaml"
        )
    except (OSError, KeyError, ValueError) as exc:
        print(f"error: cannot promote {challenger}: {exc}", file=sys.stderr)
        return 2
    bundle.write_pointer("current", challenger, models_dir=models_dir)
    bundle.write_pointer("challenger", None, models_dir=models_dir)
    details = (
        f"{previous} -> {challenger}; policy {policy_version} "
        f"(review {th['review']}, decline {th['decline']})"
    )
    es.emit_lifecycle(es_url, service, "promoted", challenger, details)
    print(f"promoted {challenger}: {details}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", required=True, choices=["challenger", "discard"])
    parser.add_argument("--es-url", default=None)
    parser.add_argument(
        "--service",
        default="fraud-retrain",
        choices=["fraud-retrain", "fraud-promote"],
        help="job name recorded on the lifecycle event",
    )
    args = parser.parse_args(argv)
    return run(args.mode, args.es_url, args.service)


if __name__ == "__main__":
    sys.exit(main())
