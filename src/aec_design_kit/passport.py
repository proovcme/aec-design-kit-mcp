"""Find candidate manufacturer documents without accepting products from search hits."""

import re
from urllib.parse import urlsplit

import pymupdf

from equipment_catalog_mcp import server as catalog

from . import storage
from .bom import norm


def find_passport(vendor, sku, files, online):
    if not online and not files:
        raise ValueError("Укажите локальные PDF или включите поиск у изготовителя")
    if len(sku.strip()) < 2 or not vendor.strip() or norm(vendor) == "all":
        raise ValueError("Задайте конкретного изготовителя и артикул")
    result = {
        "manufacturer": vendor,
        "sku": sku,
        "sources": [],
        "cards": [],
        "documents": [],
        "catalogs": [],
        "scope": "Кандидаты для сверки. Откройте документ, проверьте изготовителя, полное исполнение, редакцию, страницы и условия применения. Наличие текста не подтверждает пригодность.",
    }
    pattern = re.compile(r"(?<![\w./-])" + re.escape(sku.strip()) + r"(?![\w./-])", re.I)
    for name in dict.fromkeys(files):
        try:
            path = storage.source(name, ".pdf")
            with pymupdf.open(path) as pdf:
                if pdf.needs_pass:
                    raise ValueError("PDF защищён")
                pages = []
                empty = 0
                for no, page in enumerate(pdf, 1):
                    text = page.get_text()
                    if not text.strip():
                        empty += 1
                    if pattern.search(text):
                        pages.append(no)
                result["documents"].append(
                    dict(file=name, sha256=storage.sha(path), pages=pages, pages_without_text=empty)
                )
        except (ValueError, OSError, RuntimeError) as e:
            result["sources"].append(dict(file=name, error=str(e)))
    if online:
        try:
            response = catalog.get_product(vendor=vendor, sku=sku)
            result["sources"].extend(s.model_dump(mode="json") for s in response.sources)
            seen = set()
            for item in response.products:
                if norm(item.sku) != norm(sku):
                    continue
                result["cards"].append(
                    dict(
                        url=item.source_url,
                        name=item.name,
                        sku=item.sku,
                        lifecycle=item.lifecycle.status,
                    )
                )
                documents = sorted(
                    item.documents,
                    key=lambda d: (
                        not re.search(
                            "паспорт|руководств|монтаж|manual|datasheet", d.kind + " " + d.title, re.I
                        )
                    ),
                )
                for doc in documents:
                    if doc.url in seen:
                        continue
                    seen.add(doc.url)
                    result["documents"].append(
                        dict(
                            **doc.model_dump(),
                            card=item.source_url,
                            pdf=urlsplit(doc.url).path.lower().endswith(".pdf"),
                        )
                    )
            result["catalogs"] = [
                doc.model_dump()
                for group in catalog.list_vendor_documents(vendor=vendor)
                for doc in group.documents
                if doc.url not in seen
            ]
        except (ValueError, RuntimeError, OSError) as exc:
            result["sources"].append(dict(vendor=vendor, error=str(exc)))
    return result
