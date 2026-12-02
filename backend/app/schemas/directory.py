"""目录相关 Pydantic Schema。"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class DirectoryCreate(BaseModel):
    """创建目录请求体。"""

    name: str = Field(..., min_length=1, max_length=100, description="目录名称")
    parent_id: int = Field(0, ge=0, description="父目录 ID，0 表示根目录直属")


class DirectoryUpdate(BaseModel):
    """修改目录请求体。两个字段都可选。"""

    name: str | None = Field(None, min_length=1, max_length=100)
    parent_id: int | None = Field(None, ge=0)


class DirectoryRead(BaseModel):
    """目录响应模型。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    parent_id: int
    name: str
    created_at: datetime
