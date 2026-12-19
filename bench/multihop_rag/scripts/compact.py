"""Apply bounded native maintenance to an existing MultiHop Graph.

Every apply is an explicit model-backed revision through ``Graph.maintain``;
source rows are never edited by this script.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common  # noqa: E402


def main() -> None:
    _common.setup_env()
    parser = argparse.ArgumentParser(description="MultiHop native Graph maintenance")
    _common.add_build_args(parser)
    args = parser.parse_args()

    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    _common.init_logging(out, "compact.log")
    mcs, _ = _common.load_graph(args.output, args.token_budget)
    try:
        for round_id in range(6):
            violations = mcs.pressure()
            print(f"维护轮 {round_id}: {len(violations)} 个待维护中心")
            if not violations:
                break
            mcs.maintain(apply=True, max_centers=len(violations))
        _common.health_check(mcs, args.token_budget)
    finally:
        mcs.shutdown()
    print("原生维护完成。")


if __name__ == "__main__":
    main()
