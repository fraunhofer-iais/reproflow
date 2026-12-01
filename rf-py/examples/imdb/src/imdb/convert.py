"""Combine the IMDB train and test splits (stanfordnlp/imdb, Parquet) into one Parquet file: id, text, label, split."""
import argparse
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

SCHEMA = pa.schema([pa.field("id", pa.string()), pa.field("text", pa.string()),
                    pa.field("label", pa.string()), pa.field("split", pa.string())])
LABELS = {0: "neg", 1: "pos"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", default=os.environ.get("IMDB_DIR"),
                        help="the dataset's folder (default: $IMDB_DIR, where reproflow puts the pinned dataset)")
    parser.add_argument("--out", required=True, help="the Parquet file to write")
    args = parser.parse_args()
    if not args.raw:
        raise SystemExit("no dataset: pass --raw or set IMDB_DIR")

    columns = {name: [] for name in SCHEMA.names}
    for split in ("train", "test"):
        files = sorted(Path(args.raw).glob(f"plain_text/{split}-*.parquet"))
        if not files:
            raise SystemExit(f"{args.raw}: no plain_text/{split}-*.parquet")
        for f in files:
            table = pq.read_table(f, columns=["text", "label"])
            for i, (text, label) in enumerate(zip(table["text"].to_pylist(), table["label"].to_pylist())):
                columns["id"].append(f"{split}/{f.stem}/{i}")
                columns["text"].append(text)
                columns["label"].append(LABELS[label])
                columns["split"].append(split)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(columns, schema=SCHEMA), out, compression="zstd")
    print(f"wrote {len(columns['id'])} reviews to {out}")
    return 0
