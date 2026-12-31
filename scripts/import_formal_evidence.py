"""Publish local receipts to the existing Docker paper instance (no network downloads).

CN requires collect_cn_evidence.py and cn-open/qlib/csi300.txt from joshuaxql/qlib_data.
US requires hanshof/sp500_constituents at a91ef88fad5ace83bed1f3452f451247295bcd18.
HK uses the checked Kaggle v1 archive already retained by afq.daily_import.
CHECK requires monthly/ (yfiua/index-constituents, 7728b05d) and dojo.parquet
(AlphaDojo/dojo_stock_kline, 7cdf5755, data.parquet).
"""

import argparse
import json
from pathlib import Path
import subprocess
import shutil


def publish(market, folder):
    if market == "CHECK":
        repo = folder / "monthly"
        doc = {"LICENSE": (repo / "LICENSE").read_text(encoding="utf8")}
        for code, index in (("HK", "hsi"), ("US", "sp500")):
            doc[code] = {
                p.parent.parent.name + "-" + p.parent.name: p.read_text(encoding="utf8")
                for p in repo.glob(f"docs/*/*/constituents-{index}.json")
            }
        with (
            (folder / "dojo.parquet").open("rb") as src,
            subprocess.Popen(
                [
                    "docker",
                    "compose",
                    "exec",
                    "-T",
                    "api",
                    "python",
                    "-B",
                    "-m",
                    "afq.research_crosscheck",
                ],
                stdin=subprocess.PIPE,
            ) as proc,
        ):
            with proc.stdin as out:
                out.write(json.dumps(doc, ensure_ascii=False).encode() + b"\n")
                shutil.copyfileobj(src, out, 1024 * 1024)
            if proc.wait():
                raise RuntimeError("研究核对资料未导入")
        return
    paths = []
    if market == "CN":
        paths = [
            folder.parent / "cn-open" / "qlib" / "csi300.txt",
            *sorted((folder / "CN").glob("*.json")),
        ]
    elif market == "US":
        paths = [
            folder / "US" / name
            for name in ("LICENSE", "sp_500_historical_components.csv")
        ]
    payload = {p.name: p.read_bytes().decode("utf8") for p in paths}
    command = """import json,sys
from afq.formal_evidence import publish
files={k:v.encode() for k,v in json.load(sys.stdin).items()}
print(json.dumps(publish(sys.argv[1],files),ensure_ascii=False))
"""
    subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "api",
            "python",
            "-B",
            "-c",
            command,
            market,
        ],
        input=json.dumps(payload).encode(),
        check=True,
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("market", choices=["CN", "HK", "US", "CHECK"])
    cli.add_argument("--folder", type=Path, default=Path(".dev/formal-input"))
    args = cli.parse_args()
    publish(args.market, args.folder)
