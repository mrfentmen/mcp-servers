#!/usr/bin/env python3
"""
gumroad_write_mcp.py — WRITE-side MCP for Gumroad (api.gumroad.com v2).

Tools exposed:
  upload_and_attach(  product_id, local_paths[]  )  -> presign+PUT+complete+attach (full flow)
  create_product(     name, price_cents, description?, permalink?, tags?, file_urls? )
  update_product(     product_id, ...same fields )  (files are FULL REPLACEMENT)
  enable_product(     product_id )   -> publish
  disable_product(    product_id )   -> unpublish
  get_products()      -> quick list (id, name, price, published)

Env: GUMROAD_ACCESS_TOKEN (injected by OpenCode config).
stdlib only. Token never leaves the process.
"""
import json
import os
import sys
import urllib.parse
import urllib.request

TOKEN = os.environ.get("GUMROAD_ACCESS_TOKEN", "").strip()
API = "https://api.gumroad.com/v2"
UA = "gumroad-write-mcp/0.1 (opencode local)"

if not TOKEN:
    print(json.dumps({"error": "GUMROAD_ACCESS_TOKEN missing"}), file=sys.stderr)
    sys.exit(1)


def _req(url, data=None, method="POST", timeout=120):
    if data is None:
        body = None
    elif isinstance(data, dict):
        body = urllib.parse.urlencode(data).encode()
    else:  # list of (key, value) tuples — supports repeated Rails keys
        body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, method=method, headers={
        "User-Agent": UA,
        "Content-Type": "application/x-www-form-urlencoded",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:500]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} on {method} {url}: {detail}") from e


# ---------------------------------------------------------------- file flow

def _http_put_s3(presigned_url, path, timeout=300):
    """PUT file bytes to an S3 presigned URL; return the ETag header verbatim."""
    with open(path, "rb") as f:
        payload = f.read()
    req = urllib.request.Request(presigned_url, data=payload, method="PUT",
                                 headers={"Content-Type": "application/octet-stream"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        etag = r.headers.get("ETag") or r.headers.get("etag")
    if not etag:
        raise RuntimeError("S3 PUT returned no ETag header")
    return etag


def upload_file(local_path, external_id=None):
    """Full 4-step Gumroad upload for ONE local file. Returns (external_id, file_url)."""
    p = os.path.abspath(os.path.expanduser(local_path))
    size = os.path.getsize(p)
    filename = os.path.basename(p)

    pre = _req(f"{API}/files/presign", {"access_token": TOKEN,
                                       "filename": filename,
                                       "file_size": size})
    if not pre.get("success"):
        raise RuntimeError(f"presign failed: {pre}")

    upload_id, key = pre["upload_id"], pre["key"]
    etags = []
    for part in pre["parts"]:
        etag = _http_put_s3(part["presigned_url"], p)
        etags.append((part["part_number"], etag))

    fields = [("access_token", TOKEN), ("upload_id", upload_id), ("key", key)]
    for pn, etag in etags:
        fields.append(("parts[][part_number]", str(pn)))
        fields.append(("parts[][etag]", etag))
    comp = _req(f"{API}/files/complete", fields)
    if not comp.get("success"):
        raise RuntimeError(f"complete failed: {comp}")

    file_url = comp["file_url"]
    return {"external_id": external_id or f"mcp-{filename}", "file_url": file_url,
            "filename": filename, "bytes": size}


def attach_files(product_id, entries, extra=None):
    """PUT /v2/products/:id with files[][url] entries. FULL REPLACEMENT —
    callers must include already-attached files too (use get_products detail
    or pass them here again). extra = other fields to send in same PUT."""
    fields = [("access_token", TOKEN)]
    for e in entries:
        fields.append(("files[][external_id]", e["external_id"]))
        fields.append(("files[][url]", e["file_url"]))
    if extra:
        for k, v in extra.items():
            fields.append((k, v))
    return _req(f"{API}/products/{urllib.parse.quote(product_id, safe='')}",
                fields, method="PUT")


def full_attach_flow(product_id, local_paths):
    uploaded = [upload_file(p) for p in local_paths]
    res = attach_files(product_id, uploaded)
    return {"uploaded": uploaded, "attach_result": {
        "success": res.get("success"),
        "file_id_mappings": res.get("file_id_mappings"),
        "product_files": [f for f in (res.get("product", {}) or {}).get("files", [])][:20],
        "warning": res.get("warning") or res.get("message"),
    }}


# ------------------------------------------------------------- product ops

def _flatten_product(p):
    return {"id": p.get("id"), "name": p.get("name"),
            "price": p.get("formatted_price"), "published": p.get("published"),
            "short_url": p.get("short_url"), "category": p.get("category"),
            "tags": p.get("tags"), "file_count": len(p.get("files") or []),
            "covers": len(p.get("covers") or [])}


def tools_list():
    return {
        "upload_and_attach": {
            "name": "upload_and_attach",
            "description": ("Upload one or more local files to Gumroad (4-step "
                            "presigned flow) and attach them to a product. "
                            "NOTE: attaching to an existing product REPLACES "
                            "its whole file list with the given paths."),
            "inputSchema": {"type": "object",
                            "properties": {
                                "product_id": {"type": "string"},
                                "local_paths": {"type": "array",
                                                "items": {"type": "string"}},
                            },
                            "required": ["product_id", "local_paths"]},
        },
        "create_product": {
            "name": "create_product",
            "description": ("Create a Gumroad digital product (draft unless "
                            "publishable). Fields: name, price_cents, "
                            "description (markdown), permalink slug, tags csv."),
            "inputSchema": {"type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "price_cents": {"type": "integer"},
                                "description": {"type": "string"},
                                "permalink": {"type": "string"},
                                "tags": {"type": "string"},
                            },
                            "required": ["name", "price_cents"]},
        },
        "update_product": {
            "name": "update_product",
            "description": ("Update an existing product's fields; with files "
                            "entries, the file list is full-replacement."),
            "inputSchema": {"type": "object",
                            "properties": {
                                "product_id": {"type": "string"},
                                "name": {"type": "string"},
                                "price_cents": {"type": "integer"},
                                "description": {"type": "string"},
                                "published": {"type": "boolean"},
                            },
                            "required": ["product_id"]},
        },
        "enable_product": {
            "name": "enable_product",
            "description": "Publish a product (POST /products/:id/enable).",
            "inputSchema": {"type": "object",
                            "properties": {"product_id": {"type": "string"}},
                            "required": ["product_id"]},
        },
        "disable_product": {
            "name": "disable_product",
            "description": "Unpublish a product (POST /products/:id/disable).",
            "inputSchema": {"type": "object",
                            "properties": {"product_id": {"type": "string"}},
                            "required": ["product_id"]},
        },
        "get_products": {
            "name": "get_products",
            "description": "List products (id, name, price, published, files).",
            "inputSchema": {"type": "object", "properties": {}},
        },
    }


def tool_call(name, args):
    if name == "upload_and_attach":
        return full_attach_flow(args["product_id"], args["local_paths"])
    if name == "create_product":
        fields = {"access_token": TOKEN, "native_type": "digital",
                  "name": args["name"], "price": str(args["price_cents"])}
        for k, api_k in (("description", "description"),
                         ("permalink", "custom_permalink"),
                         ("tags", "tags")):
            if args.get(k):
                fields[api_k] = args[k]
        return _req(f"{API}/products", fields)
    if name == "update_product":
        pid = args["product_id"]
        fields = {"access_token": TOKEN}
        if args.get("name"):
            fields["name"] = args["name"]
        if args.get("price_cents") is not None:
            fields["price"] = str(args["price_cents"])
        if args.get("description"):
            fields["description"] = args["description"]
        if args.get("published") is not None:
            fields["published"] = "true" if args["published"] else "false"
        rid = urllib.parse.quote(pid, safe="")
        if args.get("published") is True:
            return _req(f"{API}/products/{rid}/enable", {"access_token": TOKEN},
                        method="PUT")
        if args.get("published") is False:
            return _req(f"{API}/products/{rid}/disable", {"access_token": TOKEN},
                        method="PUT")
        return _req(f"{API}/products/{rid}", fields, method="PUT")
    if name == "enable_product":
        rid = urllib.parse.quote(args["product_id"], safe="")
        return _req(f"{API}/products/{rid}/enable", {"access_token": TOKEN},
                    method="PUT")
    if name == "disable_product":
        rid = urllib.parse.quote(args["product_id"], safe="")
        return _req(f"{API}/products/{rid}/disable", {"access_token": TOKEN},
                    method="PUT")
    if name == "get_products":
        res = _req(f"{API}/products", {"access_token": TOKEN}, method="GET")
        prods = [_flatten_product(p) for p in res.get("products", [])]
        return {"success": True, "count": len(prods), "products": prods}
    raise ValueError(f"unknown tool {name}")


# ---------------------------------------------------------------- MCP stdio

def handle(req):
    method = req.get("method")
    rid = req.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
            "serverInfo": {"name": "gumroad-write", "version": "0.1.0"}}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid,
                "result": {"tools": list(tools_list().values())}}
    if method == "tools/call":
        p = req.get("params", {})
        try:
            out = tool_call(p.get("name"), p.get("arguments") or {})
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": json.dumps(out, indent=1)}]}}
        except Exception as e:
            return {"jsonrpc": "2.0", "id": rid, "error": {
                "code": -32603,
                "message": f"{p.get('name')} failed: {e}"}}
    if method == "notifications/initialized":
        return None
    return {"jsonrpc": "2.0", "id": rid, "error": {
        "code": -32601, "message": "method not found"}}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
