"""
Oxigraph MCP demo server.

A single, disposable process that:
  1. loads TTL files from a local directory or an S3 prefix into an
     in-memory Oxigraph store (no disk, no durable state — by design),
  2. exposes that store over MCP so an AI agent can run SPARQL.

The graph is a derived cache of the TTL source. Restarting the
container rebuilds it from source, so this process *cannot* become a
system of record. That is the whole point of the demo.

Configuration (all via environment variables):

  TTL_S3_URI     s3://bucket/prefix  -> load TTL from S3 (takes precedence)
  TTL_DIR        local directory of *.ttl files (default: /data)
  ALLOW_UPDATE   "true" to expose the sparql_update tool (default: false)
  MCP_TRANSPORT  "http" (default) or "stdio"
  HOST           bind address for http transport (default: 0.0.0.0)
  PORT           port for http transport (default: 8000)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import pyoxigraph as ox
from mcp.server.fastmcp import FastMCP

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

TTL_S3_URI = os.environ.get("TTL_S3_URI", "").strip()
TTL_DIR = os.environ.get("TTL_DIR", "/data").strip()
ALLOW_UPDATE = os.environ.get("ALLOW_UPDATE", "false").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
MCP_TRANSPORT = os.environ.get("MCP_TRANSPORT", "http").strip().lower()
HOST = os.environ.get("HOST", "0.0.0.0").strip()
PORT = int(os.environ.get("PORT", "8000"))


def log(msg: str) -> None:
    print(f"[oxigraph-mcp] {msg}", file=sys.stderr, flush=True)


# --------------------------------------------------------------------------
# Loading: build a fresh in-memory store from the TTL source
# --------------------------------------------------------------------------


def _load_from_dir(store: ox.Store, directory: str) -> int:
    path = Path(directory)
    if not path.is_dir():
        raise FileNotFoundError(f"TTL_DIR does not exist or is not a directory: {directory}")
    files = sorted(path.glob("*.ttl"))
    if not files:
        raise FileNotFoundError(f"No *.ttl files found in {directory}")
    for f in files:
        log(f"loading {f}")
        store.load(path=str(f), format=ox.RdfFormat.TURTLE)
    return len(files)


def _load_from_s3(store: ox.Store, s3_uri: str) -> int:
    import boto3  # lazy: only needed when an S3 source is configured

    parsed = urlparse(s3_uri)
    bucket = parsed.netloc
    prefix = parsed.path.lstrip("/")
    if not bucket:
        raise ValueError(f"Malformed TTL_S3_URI (no bucket): {s3_uri}")

    s3 = boto3.client("s3")
    paginator = s3.get_paginator("list_objects_v2")
    count = 0
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if not key.lower().endswith(".ttl"):
                continue
            log(f"loading s3://{bucket}/{key}")
            body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
            store.load(input=body, format=ox.RdfFormat.TURTLE)
            count += 1
    if count == 0:
        raise FileNotFoundError(f"No *.ttl objects found under {s3_uri}")
    return count


def build_store() -> ox.Store:
    """Build a brand-new in-memory store from the configured source.

    Built into a fresh store and returned only on success, so a failed
    reload never leaves a half-populated graph behind.
    """
    store = ox.Store()  # no path => purely in-memory
    if TTL_S3_URI:
        log(f"source: S3 {TTL_S3_URI}")
        n_files = _load_from_s3(store, TTL_S3_URI)
    else:
        log(f"source: directory {TTL_DIR}")
        n_files = _load_from_dir(store, TTL_DIR)
    n_triples = len(store)
    log(f"loaded {n_files} file(s), {n_triples} triple(s)")
    return store


# Module-level handle, swapped atomically on reset.
_store: ox.Store = build_store()


# --------------------------------------------------------------------------
# MCP server
# --------------------------------------------------------------------------

INSTRUCTIONS = """\
A read-only-by-default SPARQL endpoint over a small RDF graph of Standard \
Operating Procedures (SOPs) and the regulations they comply with.

The sample vocabulary (namespace sop: <https://playbook.example/sop#>):
  sop:SOP, sop:Step, sop:Regulation, sop:Department
  sop:title, sop:hasStep, sop:stepNumber, sop:stepText,
  sop:compliesWith, sop:ownedBy, sop:effectiveDate, sop:regulationCode

Example query — list every SOP with its owning department:

  PREFIX sop: <https://playbook.example/sop#>
  PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
  SELECT ?sop ?title ?dept WHERE {
    ?sop a sop:SOP ; sop:title ?title ; sop:ownedBy ?d .
    ?d rdfs:label ?dept .
  }

Use sparql_query for SELECT/ASK/CONSTRUCT/DESCRIBE. Use reset to reload \
the graph from its source files (this discards any in-session changes).
"""

mcp = FastMCP(
    "oxigraph-sop-demo",
    instructions=INSTRUCTIONS,
    host=HOST,
    port=PORT,
    stateless_http=True,
)


@mcp.tool()
def sparql_query(query: str) -> str:
    """Run a SPARQL 1.1 read query against the graph.

    SELECT and ASK return SPARQL Results JSON.
    CONSTRUCT and DESCRIBE return Turtle.

    Args:
        query: A SPARQL SELECT, ASK, CONSTRUCT, or DESCRIBE query.
    """
    try:
        result = _store.query(query)
    except (SyntaxError, ValueError) as e:
        return f"Query error: {e}"

    if isinstance(result, ox.QueryTriples):  # CONSTRUCT / DESCRIBE
        return ox.serialize(result, format=ox.RdfFormat.TURTLE).decode("utf-8")
    # SELECT (QuerySolutions) and ASK (QueryBoolean) both serialize to JSON
    return result.serialize(format=ox.QueryResultsFormat.JSON).decode("utf-8")


@mcp.tool()
def reset() -> str:
    """Reload the graph from its source TTL files.

    Rebuilds the in-memory store from the configured directory or S3
    prefix, discarding any changes made in this session. This is the
    same end state as restarting the container.
    """
    global _store
    try:
        _store = build_store()
    except Exception as e:  # surface load failures to the caller
        return f"Reset failed: {e}"
    return f"Reloaded from source. The graph now holds {len(_store)} triple(s)."


if ALLOW_UPDATE:

    @mcp.tool()
    def sparql_update(update: str) -> str:
        """Run a SPARQL 1.1 UPDATE (INSERT/DELETE) against the graph.

        Changes are in-memory only and are lost on reset or restart.
        This tool is exposed only because ALLOW_UPDATE is enabled.

        Args:
            update: A SPARQL UPDATE request.
        """
        try:
            _store.update(update)
        except (SyntaxError, ValueError) as e:
            return f"Update error: {e}"
        return f"Update applied. The graph now holds {len(_store)} triple(s)."


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


def main() -> None:
    log(f"ALLOW_UPDATE={ALLOW_UPDATE}  transport={MCP_TRANSPORT}")
    if MCP_TRANSPORT == "stdio":
        mcp.run(transport="stdio")
    elif MCP_TRANSPORT in ("http", "streamable-http"):
        log(f"serving MCP over streamable-http at http://{HOST}:{PORT}/mcp")
        mcp.run(transport="streamable-http")
    else:
        raise SystemExit(f"Unknown MCP_TRANSPORT: {MCP_TRANSPORT!r} (use 'http' or 'stdio')")


if __name__ == "__main__":
    main()
