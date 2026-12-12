import asyncio
import json
import os
import sys

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from aec_design_kit import storage


def test_stdio(sandbox):
    async def client():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-X", "utf8", "-m", "aec_design_kit.server"],
            env=dict(os.environ),
            cwd=str(sandbox),
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            names = {t.name for t in (await session.list_tools()).tools}
            assert len(names) == 52
            assert len([n for n in names if n.startswith("sp_")]) == 18
            assert len([n for n in names if n.startswith("kit_")]) == 24

            async def call(tool, **args):
                r = await session.call_tool(tool, args)
                assert not r.isError, str(r.content)[:500]
                return r.structuredContent

            vendors = (await call("list_vendors"))["result"]
            assert len(vendors) >= 19
            assert {"dkc", "systeme-electric"} <= {v["id"] for v in vendors}
            docs = (await call("list_vendor_documents", vendor="dkc"))["result"]
            assert docs and docs[0]["vendor"] == "dkc"
            assert (await call("list_catalog_watches"))["result"] == []
            sources = await call("sp_sources")
            assert "rosstandard" in {r["id"] for r in sources["items"]}
            query = await call("sp_search_documents", query="СП 900.100.2099", online=False)
            assert not query["items"]
            missing = await call("sp_open_document", url="https://invalid.invalid/no")
            assert missing["status"] == "error" and missing["error_code"] == "URL_NOT_ALLOWED"
            assert (await session.read_resource("sp://help")).contents
            assert (await call("kit_load_library"))["blocks"] >= 80
            sr = await call("kit_search_blocks", query="розетка СКС")
            assert sr["items"][0]["dynamic"]

            def data(name):
                return json.loads((storage.REPO / "examples" / name).read_text("utf8"))

            assert (await call("kit_save_assembly", name="outlet-demo", assembly=data("outlet.json")))[
                "revision"
            ] == 1
            assert (await call("kit_save_project", name="test", project=data("office.json")))[
                "revision"
            ] == 1
            method = await call("kit_design_process", discipline="СКС", stage="routes")
            assert method["stages"][0]["stage"] == "routes"
            response = await call(
                "kit_design_update",
                name="test",
                project_revision=1,
                expected_revision=0,
                preview=False,
                decisions=[
                    dict(
                        stage="inputs",
                        solution="Локальная подоснова в мм",
                        evidence=["План этажа"],
                        check="Контрольный размер 6000 мм",
                    )
                ],
            )
            assert response["design_revision"] == 1
            status = await call("kit_design_review", name="test")
            assert status["next"] == ["scope"]
            sample = data("coordination.json")
            result = await call("kit_check_interfaces", interfaces=sample["interfaces"])
            assert result["interfaces"][0]["missing"] == ["D3"]
            assert not (await call("kit_check_spec", rows=sample["rows"]))["findings"]
            journal = await call("kit_check", name="test", section="journal")
            assert journal["items"][0]["length_m"] == 5
            assert (await call("kit_inventory"))["projects"][0]["name"] == "test"
            assert (await call("kit_export_project", name="test"))["status"] == "review"

    asyncio.run(client())
