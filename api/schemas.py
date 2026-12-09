from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80)]
AccountId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{10,32}$")]
ActivityId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
Money = Annotated[Decimal, Field(ge=Decimal("0.01"), le=Decimal("10000000"), decimal_places=2)]
Quantity = Annotated[Decimal, Field(gt=0, le=100000, decimal_places=6)]
DeviceId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=1000)]


class AccountIn(BaseModel):
    owner_name: Name


class DepositIn(BaseModel):
    amount_rupees: Money
    request_id: UUID


class DemoSetupIn(BaseModel):
    request_id: UUID


class TransferIn(BaseModel):
    from_account: AccountId
    to_account: AccountId
    amount_rupees: Money
    device_id: DeviceId = "web"
    request_id: UUID


class TradeIn(BaseModel):
    symbol: Literal["RELIANCE", "TCS", "INFY", "BTC", "ETH"]
    side: Literal["BUY", "SELL"]
    quantity: Quantity
    device_id: DeviceId = "web"
    request_id: UUID


class ReviewIn(BaseModel):
    approved: bool
    note: Note


class DisputeIn(BaseModel):
    activity_id: ActivityId
    description: Note


class DisputeReviewIn(BaseModel):
    status: Literal["IN_REVIEW", "RESOLVED", "DISMISSED"]
    note: Note
