from pydantic import BaseModel, Field


class CreateOrderRequest(BaseModel):
    id: str = Field(..., min_length=1)
    customer_name: str = Field(..., min_length=1)
    total_amount: float = Field(..., gt=0)
    delivery_address: str = Field(..., min_length=1)


class RecordPaymentRequest(BaseModel):
    reference_id: str = Field(..., min_length=1)
    order_id: str = Field(..., min_length=1)
    amount: float = Field(..., gt=0)


class IssueRefundRequest(BaseModel):
    reference_id: str = Field(..., min_length=1)
    order_id: str = Field(..., min_length=1)
    amount: float = Field(..., gt=0)
    reason: str = "Customer request"


class UpdateAddressRequest(BaseModel):
    order_id: str = Field(..., min_length=1)
    new_address: str = Field(..., min_length=1)