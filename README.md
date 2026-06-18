# Oxigraph SPARQL MCP demo

A single, disposable container that loads RDF Turtle (`.ttl`) into an
**in-memory** [Oxigraph](https://github.com/oxigraph/oxigraph) store and exposes
it over [MCP](https://modelcontextprotocol.io) so an AI agent can run SPARQL.

It is intentionally small. It is a demo, and it is built so that it can only
ever be a demo — see [Disposability](#disposability-by-design).

## What it does

- Loads every `.ttl` file from a directory **or** an S3 prefix on startup.
- Serves an MCP endpoint (streamable-HTTP by default) with these tools:
  - `sparql_query(query)` — run a SPARQL `SELECT` / `ASK` / `CONSTRUCT` /
    `DESCRIBE`. `SELECT`/`ASK` return SPARQL Results JSON; `CONSTRUCT`/`DESCRIBE`
    return Turtle.
  - `reset()` — rebuild the graph from source, discarding in-session changes.
  - `sparql_update(update)` — run a SPARQL `UPDATE`. **Only present when
    `ALLOW_UPDATE=true`.** Off by default.
- Ships with a small baked-in sample SOP/compliance dataset so it runs with
  zero configuration.

## Disposability by design

The graph lives only in memory and is a derived cache of the source `.ttl`
files. There is no disk persistence. A restart rebuilds from source, so this
process **cannot become a system of record** — `reset()` and "restart" are the
same end state. The TTL files remain the single source of truth.

## Access control

There is **no authentication** in this container, on purpose: a hand-rolled
token check would look like access control without being it. Controlled access
is a deployment boundary — put it behind whatever the infra already uses (ALB +
IAM, security group, VPC, reverse proxy). The container just serves the port.

## Configuration

| Variable        | Default  | Meaning                                                        |
| --------------- | -------- | -------------------------------------------------------------- |
| `TTL_S3_URI`    | _(unset)_| `s3://bucket/prefix` to load TTL from S3. Takes precedence.     |
| `TTL_DIR`       | `/data`  | Local directory of `*.ttl` files (used when `TTL_S3_URI` unset).|
| `ALLOW_UPDATE`  | `false`  | `true` exposes the `sparql_update` write tool.                  |
| `MCP_TRANSPORT` | `http`   | `http` (streamable-HTTP) or `stdio`.                            |
| `HOST`          | `0.0.0.0`| Bind address for HTTP transport.                               |
| `PORT`          | `8000`   | Port for HTTP transport. MCP endpoint is at `/mcp`.            |

S3 access uses the standard AWS credential chain (instance role, env vars,
etc.) — nothing app-specific to configure.

## Run it

### Docker (baked-in sample data)

```bash
docker build -t oxigraph-mcp-demo .
docker run --rm -p 8000:8000 oxigraph-mcp-demo
# MCP endpoint: http://localhost:8000/mcp
```

### Docker, pointed at your own data

```bash
# A local folder of .ttl files:
docker run --rm -p 8000:8000 -v /path/to/ttl:/data oxigraph-mcp-demo

# Or an S3 prefix (credentials via the usual AWS chain):
docker run --rm -p 8000:8000 \
  -e TTL_S3_URI=s3://my-bucket/sops/ \
  oxigraph-mcp-demo
```

### Local, without Docker

```bash
python -m venv venv && . venv/bin/activate
pip install -r requirements.txt
TTL_DIR=./data python server.py
```

## Using the MCP server

The endpoint is streamable-HTTP at `http://<host>:<port>/mcp`.

### Poke it interactively

The MCP Inspector is the quickest way to click around:

```bash
npx @modelcontextprotocol/inspector
# then connect to: http://localhost:8000/mcp  (transport: Streamable HTTP)
```

### Wire it into an MCP client

For clients that take a URL (streamable-HTTP):

```json
{
  "mcpServers": {
    "oxigraph-sop-demo": {
      "url": "http://localhost:8000/mcp"
    }
  }
}
```

For a client that speaks stdio, run the container with `MCP_TRANSPORT=stdio`
and launch it as the command instead of exposing a port.

### Smoke test from Python

```python
import asyncio
from mcp.client.streamable_http import streamablehttp_client
from mcp.client.session import ClientSession

async def main():
    async with streamablehttp_client("http://localhost:8000/mcp") as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool("sparql_query", {"query": """
                PREFIX sop: <https://playbook.example/sop#>
                PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
                SELECT ?title ?dept WHERE {
                  ?s a sop:SOP ; sop:title ?title ; sop:ownedBy ?d .
                  ?d rdfs:label ?dept .
                } ORDER BY ?title
            """})
            print(res.content[0].text)

asyncio.run(main())
```

## Sample data vocabulary

Namespace `sop: <https://playbook.example/sop#>`:

- Classes: `sop:SOP`, `sop:Step`, `sop:Regulation`, `sop:Department`
- Properties: `sop:title`, `sop:hasStep`, `sop:stepNumber`, `sop:stepText`,
  `sop:compliesWith`, `sop:ownedBy`, `sop:effectiveDate`, `sop:regulationCode`

To use your own ontology, just point the container at your TTL — nothing in the
server hard-codes this vocabulary.
