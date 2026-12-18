from __future__ import annotations

import math
from typing import Any


def paginate_items(
    items: list[Any], *, page: int | None = None, page_size: int | None = None
) -> tuple[list[Any], dict[str, int]]:
    """Slice a list deterministically and return standard pagination metadata."""
    total = len(items)
    if page is None and page_size is None:
        effective_size = max(1, total) if total > 0 else 20
        return items, {
            "page": 1,
            "page_size": effective_size,
            "total": total,
            "total_pages": 1 if total > 0 else 0,
        }

    eff_page = max(1, page or 1)
    eff_size = max(1, min(page_size or 20, 200))
    total_pages = math.ceil(total / eff_size) if total > 0 else 0
    start = (eff_page - 1) * eff_size
    end = start + eff_size
    return items[start:end], {
        "page": eff_page,
        "page_size": eff_size,
        "total": total,
        "total_pages": total_pages,
    }
