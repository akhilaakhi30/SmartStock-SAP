from datetime import date
from pydantic import BaseModel, ConfigDict, Field

class SupplierIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    contact: str = ""
    email: str = ""
    lead_time_days: int = Field(default=7, ge=1, le=365)
class SupplierOut(SupplierIn):
    id: int
    model_config = ConfigDict(from_attributes=True)
class ProductIn(BaseModel):
    product_code: str = Field(min_length=2, max_length=30)
    name: str = Field(min_length=2, max_length=120)
    category: str
    stock: int = Field(ge=0)
    min_stock: int = Field(ge=0)
    max_stock: int = Field(ge=0)
    unit_price: float = Field(ge=0)
    supplier_id: int | None = None
    lead_time_days: int = Field(ge=1, le=365)
class ProductOut(ProductIn):
    id: int
    supplier: SupplierOut | None = None
    model_config = ConfigDict(from_attributes=True)
class RequisitionIn(BaseModel):
    product_id: int
    quantity: int = Field(gt=0)
class StatusIn(BaseModel):
    status: str

class ChatMessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
