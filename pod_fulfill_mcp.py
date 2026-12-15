#!/usr/bin/env python3
"""
pod_fulfill_mcp.py — Printify fulfillment MCP (via api.printify.com/v1 JWT bearer).

Tools:
  ping()                       -> list shops (id, title, channel)
  find_blueprints(query)       -> search catalog blueprint titles
  blueprint_providers(bp)      -> print providers for a blueprint
  blueprint_variants(bp, pid)  -> variant ids for blueprint+provider
  upload_design(local_path)    -> base64 image upload, returns design id
  create_product(...)          -> full draft create (requires design, variants+price, print_areas)
  list_products(shop) / get_product(shop, product) / delete_product(...)
  publish_product(shop, product) -> push to connected channel
  place_order(shop, product, ...) -> buy fulfillment from Printify using buyer address
  order_status(shop, order_id)    -> production + tracking status

Env: PRINTIFY_TOKEN (injected by OpenCode config). stdlib only.
"""
import base64
import json
import os
import sys
import urllib.error
import urllib.request

TOKEN = os.environ.get("PRINTIFY_TOKEN", "").strip()
API = "https://api.printify.com/v1"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

if not TOKEN:
    print(json.dumps({"error": "PRINTIFY_TOKEN missing"}), file=sys.stderr)
    sys.exit(1)


def _req(url, method="GET", data=None, timeout=60):
    headers = {"Authorization": f"Bearer {TOKEN}", "User-Agent": UA,
               "Accept": "application/json", "Content-Type": "application/json"}
    r2 = urllib.request.Request(url, headers=headers, method=method,
                                data=json.dumps(data).encode() if data else None)
    try:
        with urllib.request.urlopen(r2, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace")), None
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", "replace")[:400]
        except Exception:
            body = ""
        return None, f"HTTP {e.code}: {body}"
    except Exception as e:
        return None, repr(e)[:200]


# ------------------------------------------------------------------ reads

def ping():
    shops, e = _req(f"{API}/shops.json")
    if e:
        return {"error": e}
    return {"success": True,
            "shops": [{"id": s.get("id"), "title": s.get("title"),
                       "channel": s.get("sales_channel")} for s in shops]}


def find_blueprints(query):
    bps, e = _req(f"{API}/catalog/blueprints.json")
    if e:
        return {"error": e}
    q = query.lower()
    hits = [{"id": b["id"], "title": b["title"]} for b in bps if q in b["title"].lower()]
    return {"total_catalog": len(bps), "matches": hits[:30]}


def blueprint_providers(bp):
    provs, e = _req(f"{API}/catalog/blueprints/{bp}/print_providers.json")
    if e:
        return {"error": e}
    return {"providers": [{"id": p["id"], "title": p.get("title"),
                           "location": p.get("location")} for p in provs]}


def blueprint_variants(bp, pid):
    vs, e = _req(f"{API}/catalog/blueprints/{bp}/print_providers/{pid}/variants.json")
    if e:
        return {"error": e}
    return {"variants": [{"id": v["id"], "title": v.get("title"),
                          "price": v.get("price")} for v in vs.get("variants", [])]}


def list_products(shop):
    prods, e = _req(f"{API}/shops/{shop}/products.json")
    if e:
        return {"error": e}
    return {"products": [{"id": p.get("id"), "title": p.get("title"),
                          "visible": p.get("visible")} for p in prods.get("data", [])]}


def get_product(shop, product):
    p, e = _req(f"{API}/shops/{shop}/products/{product}.json")
    return {"error": e} if e else p


# ------------------------------------------------------------------ writes

def upload_design(local_path):
    path = os.path.abspath(os.path.expanduser(local_path))
    b64 = base64.b64encode(open(path, "rb").read()).decode()
    up, e = _req(f"{API}/uploads/images.json", "POST",
                 {"file_name": os.path.basename(path), "contents": b64})
    if e:
        return {"error": e}
    return {"success": True, "id": up.get("id"), "preview": up.get("preview_url")}


def create_product(shop, blueprint_id, provider_id, variant_ids, price_cents,
                   title, design_id, description="", position="front"):
    """Full draft with design on one print position (multi-position later)."""
    payload = {
        "title": title,
        "description": description or title,
        "blueprint_id": int(blueprint_id),
        "print_provider_id": int(provider_id),
        "variants": [{"id": int(v), "price": int(price_cents)} for v in variant_ids],
        "print_areas": [{
            "variant_ids": [int(v) for v in variant_ids],
            "placeholders": [{
                "position": position,
                "images": [{"id": design_id, "x": 0.5, "y": 0.5,
                            "scale": 1.0, "angle": 0}],
            }],
        }],
    }
    p, e = _req(f"{API}/shops/{shop}/products.json", "POST", payload)
    if e:
        return {"error": e}
    costs = [{"variant": v.get("id"), "retail": v.get("price"), "cost": v.get("cost")}
             for v in (p.get("variants") or [])]
    return {"success": True, "id": p.get("id"), "title": p.get("title"),
            "per_variant_cost": costs}


def publish_product(shop, product):
    res, e = _req(f"{API}/shops/{shop}/products/{product}/publish.json", "POST",
                  {"title": True, "description": True, "images": True,
                   "variants": True, "tags": True})
    return {"error": e} if e else res


def delete_product(shop, product):
    d, e = _req(f"{API}/shops/{shop}/products/{product}.json", "DELETE")
    return {"success": True} if d is not None else {"error": e}


def place_order(shop, product_id, variant_id, quantity, buyer):
    """Fulfill an external (e.g. Facebook Marketplace) sale via Printify.
    buyer = {first_name,last_name,email,phone,address1,city,state,zip,country}"""
    addr = {
        "first_name": buyer.get("first_name", ""),
        "last_name": buyer.get("last_name", ""),
        "email": buyer.get("email"),
        "phone": buyer.get("phone"),
        "address1": buyer.get("address1", ""),
        "address2": buyer.get("address2"),
        "city": buyer.get("city", ""),
        "state": buyer.get("state", ""),
        "zip": buyer.get("zip", ""),
        "country": buyer.get("country", "US"),
    }
    payload = {
        "external_order_id": buyer.get("external_id", "manual-sale"),
        "line_items": [{"product_id": product_id, "variant_id": int(variant_id),
                        "quantity": int(quantity)}],
        "shipping_method": "standard",
        "is_printify_express": False,
        "sendShippingNotification": True,
        "address_to": addr,
    }
    res, e = _req(f"{API}/shops/{shop}/orders.json", "POST", payload)
    if e:
        return {"error": e}
    return {"success": True, "order_id": res.get("id")}


def order_status(shop, order_id):
    o, e = _req(f"{API}/shops/{shop}/orders/{order_id}.json")
    if e:
        return {"error": e}
    ships = []
    for s in (o.get("shipments") or []):
        ships.append({"carrier": s.get("carrier"), "number": s.get("number"),
                      "url": s.get("url"), "delivered_at": s.get("delivered_at")})
    return {"order_id": o.get("id"), "status": o.get("status"),
            "fulfillment": o.get("fulfillment_status"),
            "tracking": ships}


# ---------------------------------------------------------------- MCP stdio

TOOLS = [
    ("ping", "List Printify shops for this account.", {}),
    ("find_blueprints", "Search the 2,887-product Printify catalog by keyword.",
     {"query": {"type": "string"}}),
    ("blueprint_providers", "List print providers for a blueprint (cost varies by provider!).",
     {"blueprint_id": {"type": "integer"}}),
    ("blueprint_variants", "Variant ids for blueprint + provider.",
     {"blueprint_id": {"type": "integer"}, "provider_id": {"type": "integer"}}),
    ("upload_design", "Upload a local PNG/JPG; returns design id for create_product.",
     {"local_path": {"type": "string"}}),
    ("create_product", "Create draft product with design. Returns id + real per-variant costs.",
     {"shop_id": {"type": "integer"}, "blueprint_id": {"type": "integer"},
      "provider_id": {"type": "integer"},
      "variant_ids": {"type": "array", "items": {"type": "integer"}},
      "price_cents": {"type": "integer"}, "title": {"type": "string"},
      "design_id": {"type": "string"},
      "description": {"type": "string"},
      "position": {"type": "string"}}),
    ("list_products", "All products in a shop.",
     {"shop_id": {"type": "integer"}}),
    ("get_product", "One product full record (variants, costs, images).",
     {"shop_id": {"type": "integer"}, "product_id": {"type": "string"}}),
    ("publish_product", "Push draft live to its connected sales channel.",
     {"shop_id": {"type": "integer"}, "product_id": {"type": "string"}}),
    ("delete_product", "Delete a product (cleanup).",
     {"shop_id": {"type": "integer"}, "product_id": {"type": "string"}}),
    ("place_order", "Fulfill an external sale: create Printify order w/ buyer address.",
     {"shop_id": {"type": "integer"}, "product_id": {"type": "string"},
      "variant_id": {"type": "integer"}, "quantity": {"type": "integer"},
      "buyer": {"type": "object"}}),
    ("order_status", "Production + tracking status for an order.",
     {"shop_id": {"type": "integer"}, "order_id": {"type": "string"}}),
]

REQUIRED = {
    "ping": [],
    "find_blueprints": ["query"],
    "blueprint_providers": ["blueprint_id"],
    "blueprint_variants": ["blueprint_id", "provider_id"],
    "upload_design": ["local_path"],
    "create_product": ["shop_id", "blueprint_id", "provider_id", "variant_ids",
                       "price_cents", "title", "design_id"],
    "list_products": ["shop_id"],
    "get_product": ["shop_id", "product_id"],
    "publish_product": ["shop_id", "product_id"],
    "delete_product": ["shop_id", "product_id"],
    "place_order": ["shop_id", "product_id", "variant_id", "quantity", "buyer"],
    "order_status": ["shop_id", "order_id"],
}

SCHEMA = {name: {"type": "object", "properties": props,
                 "required": REQUIRED.get(name, [])}
          for name, _, props in TOOLS}


def tools_list():
    return [{"name": n, "description": d, "inputSchema": SCHEMA[n]}
            for n, d, _ in TOOLS]


def tool_call(name, a):
    if name == "ping":
        return ping()
    if name == "find_blueprints":
        return find_blueprints(a["query"])
    if name == "blueprint_providers":
        return blueprint_providers(a["blueprint_id"])
    if name == "blueprint_variants":
        return blueprint_variants(a["blueprint_id"], a["provider_id"])
    if name == "upload_design":
        return upload_design(a["local_path"])
    if name == "create_product":
        return create_product(a["shop_id"], a["blueprint_id"], a["provider_id"],
                              a["variant_ids"], a["price_cents"], a["title"],
                              a["design_id"], a.get("description", ""),
                              a.get("position", "front"))
    if name == "list_products":
        return list_products(a["shop_id"])
    if name == "get_product":
        return get_product(a["shop_id"], a["product_id"])
    if name == "publish_product":
        return publish_product(a["shop_id"], a["product_id"])
    if name == "delete_product":
        return delete_product(a["shop_id"], a["product_id"])
    if name == "place_order":
        return place_order(a["shop_id"], a["product_id"], a["variant_id"],
                           a["quantity"], a["buyer"])
    if name == "order_status":
        return order_status(a["shop_id"], a["order_id"])
    raise ValueError(f"unknown tool {name}")


def handle(req):
    method = req.get("method")
    rid = req.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
            "serverInfo": {"name": "pod-fulfill", "version": "0.1.0"}}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": tools_list()}}
    if method == "tools/call":
        p = req.get("params", {})
        try:
            out = tool_call(p.get("name"), p.get("arguments") or {})
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": json.dumps(out, indent=1)}]}}
        except Exception as e:
            return {"jsonrpc": "2.0", "id": rid, "error": {
                "code": -32603, "message": f"{p.get('name')} failed: {e}"}}
    if method == "notifications/initialized":
        return None
    return {"jsonrpc": "2.0", "id": rid,
            "error": {"code": -32601, "message": "method not found"}}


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
