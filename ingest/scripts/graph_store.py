"""Load a local N-Triples dump for QA scripts (checks.py, dups.py)."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

import pyoxigraph as ox

BASE = "https://teamsbalkans.teamof.top/"
PREFIXES = """PREFIX schema:<https://schema.org/> PREFIX pb:<https://teamsbalkans.teamof.top/ontology/> PREFIX rdf:<http://www.w3.org/1999/02/22-rdf-syntax-ns#> PREFIX dct:<http://purl.org/dc/terms/> PREFIX prov:<http://www.w3.org/ns/prov#> PREFIX rdfs:<http://www.w3.org/2000/01/rdf-schema#> PREFIX e:<https://teamsbalkans.teamof.top/entity/> PREFIX owl:<http://www.w3.org/2002/07/owl#>
"""


def load_store(nt_path: str | Path) -> ox.Store:
    path = Path(nt_path)
    if not path.is_file():
        raise SystemExit(f"N-Triples dump not found: {path}")
    store = ox.Store()
    store.bulk_load(path=str(path), format=ox.RdfFormat.N_TRIPLES)
    return store


def add_nt_arg(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.add_argument(
        "--nt",
        default=os.environ.get("GRAPH_NT", ""),
        help="Path to an N-Triples dump (or set GRAPH_NT)",
    )
    parser.add_argument("--out", default="", help="Write JSON report to this path")
    return parser


def require_nt(args: argparse.Namespace) -> Path:
    if not args.nt:
        raise SystemExit("Pass --nt path/to/graph.nt or set GRAPH_NT. See .env.example.")
    return Path(args.nt)
