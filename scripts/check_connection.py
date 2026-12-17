"""Exercise the actual local Codex stdio registration, including project readback if supplied."""

import argparse
import asyncio
import os
import tomllib
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("project", nargs="?")
    parser.add_argument(
        "--online", action="store_true", help="Check public vendor and standards sources"
    )
    args = parser.parse_args()
    cfg = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "config.toml"
    options = tomllib.loads(cfg.read_text("utf-8-sig"))["mcp_servers"]["aec-design-kit"]
    params = StdioServerParameters(
        command=options["command"],
        args=options["args"],
        cwd=str(Path.home()),
        env={**os.environ, **options.get("env", {})},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = await session.list_tools()

        async def call(tool, **kwargs):
            result = await session.call_tool(tool, kwargs)
            if result.isError:
                raise RuntimeError(str(result.content)[:600])
            return result.structuredContent

        assert {
            "kit_review_sheet",
            "kit_review_volume",
            "kit_design_process",
            "kit_check_panels",
            "kit_compare_networks",
        } <= {tool.name for tool in tools.tools}
        assert "general" in (await call("kit_review_volume"))["checks"]
        assert len((await call("kit_design_process", discipline="СКС"))["stages"]) == 11
        vendors = (await call("list_vendors"))["result"]
        sources = (await call("sp_sources"))["items"]
        print("Catalog", len(vendors), "vendors, standards sources", ",".join(s["id"] for s in sources))
        inv = await call("kit_inventory")
        library = await call("kit_search_blocks", query="", limit=200)
        print(
            "MCP",
            len(tools.tools),
            "tools,",
            len(inv["projects"]),
            "projects,",
            library["total"],
            "blocks",
        )
        for q in [
            "розетка СКС",
            "дифавтомат",
            "камера СОТ",
            "проход СКУД",
            "существующее оборудование",
        ]:
            first = (await call("kit_search_blocks", query=q))["items"][0]
            print(q, (await call("kit_block", block_id=first["id"]))["current"])
        if args.online:
            failures = []
            for vendor, sku in (("systeme-electric", "BA10-007B"), ("dkc", "35026")):
                product = await call("get_product", vendor=vendor, sku=sku)
                print(vendor, sku, product["sources"][0]["status"])
                if not any(item["sku"] == sku for item in product["products"]):
                    failures.append(product["sources"][0]["note"] or "No matching product")
            search = await call("sp_search_documents", query="СП 256.1325800.2016", limit=1)
            print(
                "Standards search",
                search["status"],
                len(search.get("items", [])),
                search.get("source_errors", []),
            )
            if not search.get("items"):
                failures.append("Search returned no matches")
            if failures:
                raise RuntimeError(" / ".join(failures))
        if args.project:
            name = args.project
            record = await call("kit_record", kind="project", name=name)
            print("revision", record["revision"])
            report = await call("kit_check", name=name, section="journal", limit=1)
            print(report["status"], report["coverage"], report["counts"])
            print(report["items"][:1])
            sheets = await call("kit_record", kind="project", name=name, section="sheets", limit=200)
            for drawing in sorted({s["drawing_id"] for s in sheets["data"] if s["drawing_id"]}):
                print(drawing, (await call("kit_dwg_spec", drawing_id=drawing, limit=1))["total"])


if __name__ == "__main__":
    asyncio.run(main())
