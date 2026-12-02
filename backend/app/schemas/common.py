"""通用 schemas - 分页响应等。"""

from typing import Generic, TypeVar
from pydantic import BaseModel, Field

T = TypeVar("T")


class PaginatedResponse(BaseModel, Generic[T]):
    """统一分页响应。"""

    items: list[T] = Field(..., description="本页数据")
    total: int = Field(..., description="总记录数")
    page: int = Field(..., description="当前页码，从 1 开始")
    page_size: int = Field(..., description="每页条数")
