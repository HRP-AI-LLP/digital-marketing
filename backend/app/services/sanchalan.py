"""Pull published products from a SanchalanOS workspace's public showcase API.

Read-only, no secret: GET {base}/api/public/showcase?kind=product with the workspace slug in the
`x-tenant` header. Only items the workspace has published AND made public are returned.
"""
from __future__ import annotations

import httpx


async def fetch_showcase_products(base_url: str, workspace: str) -> list[dict]:
    base = (base_url or "").rstrip("/")
    slug = (workspace or "").strip()
    if not base:
        raise ValueError("SanchalanOS base URL is not configured.")
    if not slug:
        raise ValueError("Enter your SanchalanOS workspace (the slug, e.g. 'hrp').")
    url = f"{base}/api/public/showcase"
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            r = await client.get(url, params={"kind": "product"}, headers={"x-tenant": slug})
            r.raise_for_status()
            data = r.json()
    except httpx.HTTPError as e:
        raise ValueError(f"Could not reach SanchalanOS at {base} ({e.__class__.__name__}).") from e
    if not isinstance(data, dict) or data.get("tenant") is None:
        raise ValueError(f"Workspace '{slug}' was not found on SanchalanOS, or it has no public showcase.")
    items = data.get("items") or []
    return [it for it in items if isinstance(it, dict) and it.get("kind") == "product"]
