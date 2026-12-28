from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any, ClassVar

from pydantic import BaseModel, Field, model_validator

from app.core.business_clock import business_today


class BusinessDateDefaults(BaseModel):
    business_date_fields: ClassVar[tuple[str, ...]] = ()

    @model_validator(mode='after')
    def default_business_dates(self):
        for field_name in self.business_date_fields:
            value = getattr(self, field_name, None)
            if value is None or (isinstance(value, str) and not value.strip()):
                setattr(self, field_name, business_today())
        return self


class FinancialAccountCreate(BaseModel):
    name: str
    code: str | None = None
    account_type: str
    subtype: str | None = None
    currency: str = 'PHP'
    is_active: bool = True
    requires_daily_reconciliation: bool = True
    reconciliation_mode: str = 'daily'
    requires_physical_count: bool = False
    reconciliation_day_of_week: int | None = None
    reconciliation_day_of_month: int | None = None
    variance_tolerance: float = 0
    approval_required_on_variance: bool = True
    opening_balance: float = 0
    current_balance: float | None = None
    department: str | None = None
    notes: str | None = None


class FinancialAccountUpdate(BaseModel):
    name: str | None = None
    code: str | None = None
    account_type: str | None = None
    subtype: str | None = None
    currency: str | None = None
    is_active: bool | None = None
    requires_daily_reconciliation: bool | None = None
    reconciliation_mode: str | None = None
    requires_physical_count: bool | None = None
    reconciliation_day_of_week: int | None = None
    reconciliation_day_of_month: int | None = None
    variance_tolerance: float | None = None
    approval_required_on_variance: bool | None = None
    opening_balance: float | None = None
    current_balance: float | None = None
    department: str | None = None
    notes: str | None = None


class MoneyTransactionCreate(BusinessDateDefaults):
    business_date_fields = ('transaction_date',)
    transaction_date: str | None = None
    transaction_at: str | None = None
    direction: str
    financial_account_id: int
    module: str = 'finance'
    category: str | None = None
    subcategory: str | None = None
    level3_item: str | None = None
    amount: float
    payment_method: str | None = 'cash'
    reference_no: str | None = None
    counterparty_name: str | None = None
    notes: str | None = None
    linked_record_type: str | None = None
    linked_record_id: int | None = None
    receivable_id: int | None = None
    payable_id: int | None = None
    bir_include: bool = False
    status: str = 'posted'
    auto_post_accounting: bool = False
    allow_overdraw: bool = False
    external_source: str | None = None
    external_id: str | None = None


class MoneyTransactionUpdate(BaseModel):
    transaction_date: str | None = None
    transaction_at: str | None = None
    direction: str | None = None
    financial_account_id: int | None = None
    module: str | None = None
    category: str | None = None
    subcategory: str | None = None
    level3_item: str | None = None
    amount: float | None = None
    payment_method: str | None = None
    reference_no: str | None = None
    counterparty_name: str | None = None
    notes: str | None = None
    linked_record_type: str | None = None
    linked_record_id: int | None = None
    receivable_id: int | None = None
    payable_id: int | None = None
    bir_include: bool | None = None
    status: str | None = None
    auto_post_accounting: bool = False
    allow_overdraw: bool = False


class AccountTransferCreate(BusinessDateDefaults):
    business_date_fields = ('transfer_date',)
    transfer_date: str | None = None
    transfer_at: str | None = None
    from_account_id: int
    to_account_id: int
    amount: float
    reference_no: str | None = None
    notes: str | None = None
    status: str = 'posted'
    auto_post_accounting: bool = False
    allow_overdraw: bool = False
    external_source: str | None = None
    external_id: str | None = None


class AccountTransferUpdate(BaseModel):
    transfer_date: str | None = None
    transfer_at: str | None = None
    from_account_id: int | None = None
    to_account_id: int | None = None
    amount: float | None = None
    reference_no: str | None = None
    notes: str | None = None
    status: str | None = None
    auto_post_accounting: bool = False
    allow_overdraw: bool = False


class CashflowActionPayload(BusinessDateDefaults):
    business_date_fields = ('action_date',)
    action_date: str | None = None
    reason: str | None = None


class CashCountLineInput(BaseModel):
    line_label: str
    amount: float
    notes: str | None = None
    sort_order: int = 0


# Centavos, with separate identities for the circulating P20 bill and coin.
PHP_DENOMINATIONS = {
    'bill_1000': (100000, 'PHP denomination: 1000 bill'),
    'bill_500': (50000, 'PHP denomination: 500 bill'),
    'bill_200': (20000, 'PHP denomination: 200 bill'),
    'bill_100': (10000, 'PHP denomination: 100 bill'),
    'bill_50': (5000, 'PHP denomination: 50 bill'),
    'bill_20': (2000, 'PHP denomination: 20 bill'),
    'coin_20': (2000, 'PHP denomination: 20 coin'),
    'coin_10': (1000, 'PHP denomination: 10 coin'),
    'coin_5': (500, 'PHP denomination: 5 coin'),
    'coin_1': (100, 'PHP denomination: 1 coin'),
    'coin_025': (25, 'PHP denomination: 25 centavo'),
    'coin_010': (10, 'PHP denomination: 10 centavo'),
    'coin_005': (5, 'PHP denomination: 5 centavo'),
    'coin_001': (1, 'PHP denomination: 1 centavo'),
}
PieceCount = Annotated[int, Field(strict=True, ge=0, le=999999)]


class CashReconciliationCreate(BaseModel):
    financial_account_id: int
    reconciliation_date: str
    shift_name: str | None = None
    actual_counted: float
    status: str = 'counted'
    counted_by: str | None = None
    notes: str | None = None
    lines: list[CashCountLineInput] = Field(default_factory=list)
    denomination_counts: dict[str, PieceCount] | None = None

    @model_validator(mode='after')
    def validate_denomination_counts(self):
        if self.denomination_counts is None:
            if any(line.line_label.startswith('PHP denomination:') for line in self.lines):
                raise ValueError('Submit denomination piece counts instead of denomination lines.')
            return self
        if not self.denomination_counts:
            raise ValueError('Enter at least one denomination count, including zero if empty.')
        if set(self.denomination_counts) - PHP_DENOMINATIONS.keys():
            raise ValueError('Unknown Philippine denomination.')
        if self.lines:
            raise ValueError('Denomination lines are generated from the piece counts.')
        total_centavos = sum(PHP_DENOMINATIONS[key][0] * pieces
                             for key, pieces in self.denomination_counts.items())
        if Decimal(str(self.actual_counted)) != Decimal(total_centavos) / 100:
            raise ValueError('Counted amount must equal the denomination total.')
        self.lines = [
            CashCountLineInput(line_label=label, amount=centavos * self.denomination_counts[key] / 100,
                               notes=f'Pieces: {self.denomination_counts[key]}', sort_order=index)
            for index, (key, (centavos, label)) in enumerate(PHP_DENOMINATIONS.items())
            if key in self.denomination_counts
        ]
        # Actor attribution must be taken from the existing authenticated service context.
        self.counted_by = None
        return self

    def validate_denomination_account(self, account):
        if self.denomination_counts is not None and (
            not account.is_active or not account.requires_physical_count
            or account.account_type not in {'cash_drawer', 'petty_cash', 'safe'}
            or account.currency != 'PHP'
        ):
            raise ValueError('Denominations require an active physical PHP cash account.')



class ReceivableCreate(BusinessDateDefaults):
    business_date_fields = ('transaction_date',)
    source_type: str | None = None
    source_id: int | None = None
    counterparty_name: str
    receivable_type: str = 'guest_balance'
    transaction_date: str | None = None
    due_date: str | None = None
    gross_amount: float
    amount_collected: float = 0
    status: str = 'open'
    notes: str | None = None
    bir_include: bool = False
    external_source: str | None = None
    external_id: str | None = None
    reverses_source_type: str | None = None
    reverses_source_id: int | None = None


class ReceivableCollectPayload(BusinessDateDefaults):
    business_date_fields = ('collection_date',)
    amount: float
    collection_date: str | None = None
    financial_account_id: int
    payment_method: str | None = 'cash'
    reference_no: str | None = None
    notes: str | None = None
    module: str = 'finance'
    category: str = 'Receivables'
    subcategory: str = 'Guest Receivables'
    level3_item: str = 'Guest Balance'
    auto_post_accounting: bool = False


class PayableCreate(BusinessDateDefaults):
    business_date_fields = ('bill_date',)
    source_type: str | None = None
    source_id: int | None = None
    supplier_name: str
    payable_type: str = 'supplier_bill'
    bill_date: str | None = None
    due_date: str | None = None
    gross_amount: float
    amount_paid: float = 0
    status: str = 'open'
    notes: str | None = None
    bir_include: bool = False


class PayablePayPayload(BusinessDateDefaults):
    business_date_fields = ('payment_date',)
    amount: float
    payment_date: str | None = None
    financial_account_id: int
    payment_method: str | None = 'cash'
    reference_no: str | None = None
    notes: str | None = None
    module: str = 'finance'
    category: str = 'Payables'
    subcategory: str = 'Supplier Payables'
    level3_item: str = 'Inventory Suppliers'
    auto_post_accounting: bool = False


class CashflowTemplateCreate(BaseModel):
    name: str
    direction: str
    default_module: str = 'finance'
    default_category: str | None = None
    default_subcategory: str | None = None
    default_level3_item: str | None = None
    default_account_id: int | None = None
    default_payment_method: str | None = None
    default_bir_include: bool = False
    default_notes: str | None = None
    is_active: bool = True


class CashflowTemplateUpdate(BaseModel):
    name: str | None = None
    direction: str | None = None
    default_module: str | None = None
    default_category: str | None = None
    default_subcategory: str | None = None
    default_level3_item: str | None = None
    default_account_id: int | None = None
    default_payment_method: str | None = None
    default_bir_include: bool | None = None
    default_notes: str | None = None
    is_active: bool | None = None


class CashflowSummaryQuery(BusinessDateDefaults):
    business_date_fields = ('date',)
    date: str | None = None


class CashflowFilterQuery(BaseModel):
    account_id: int | None = None
    start_date: str | None = None
    end_date: str | None = None
    direction: str | None = None
    module: str | None = None
    status: str | None = None
    q: str | None = None
    limit: int = 200


class AccountLedgerQuery(BaseModel):
    account_id: int
    start_date: str | None = None
    end_date: str | None = None
    include_reconciliations: bool = True
    limit: int = 500


class CashflowTemplateLaunchPayload(BaseModel):
    template_id: int
    overrides: dict[str, Any] = Field(default_factory=dict)
