"""All database tables. Import them from here: `from app.models import Product`."""

from app.models.accounts import (
    Branch,
    Organisation,
    PasswordResetCode,
    User,
    UserRole,
    UserSession,
)
from app.models.base import Base, CommonColumns
from app.models.catalogue import (
    Category,
    PriceChange,
    PriceChangeStatus,
    Product,
    Supplier,
    supplier_products,
)
from app.models.intelligence import (
    Confidence,
    Forecast,
    ForecastSummary,
    Recommendation,
    RecommendationStatus,
    RecommendationType,
    SalesHistory,
    SpecialDay,
    Task,
    TaskStatus,
)
from app.models.layout import Cell, ShelfRow, StorageType, Zone
from app.models.operations import (
    ApprovalStatus,
    CountLine,
    CountScope,
    CountStatus,
    DisposalMethod,
    RemovalType,
    StockCount,
    StockRemoval,
)
from app.models.sales import (
    CustomerReturn,
    PaymentMethod,
    Promotion,
    PromotionItem,
    PromotionStatus,
    PromotionType,
    ReturnStatus,
    Sale,
    SaleItem,
    SaleStatus,
    Shift,
)
from app.models.stock import (
    Acceptance,
    Batch,
    BatchLocation,
    BatchStatus,
    Delivery,
    MovementType,
    StockMovement,
)
from app.models.system import (
    AuditLog,
    Channel,
    JobRun,
    Notification,
    NotificationPreference,
    OutboxMessage,
    OutboxStatus,
    Severity,
)

__all__ = [name for name in dir() if not name.startswith("_")]
