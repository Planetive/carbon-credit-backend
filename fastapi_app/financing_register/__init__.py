"""Organisation-owned financing facility register. Not reportable."""

MODULE_CODE = "financing_register"
FEATURE_FLAG = "FINANCING_REGISTER_ENABLED"

INSTRUMENT_TYPES = (
    "term_loan",
    "revolving_credit",
    "working_capital",
    "project_finance",
    "mortgage",
    "vehicle_finance",
    "bond",
    "equity_investment",
    "other_debt",
    "other",
)

INSTRUMENT_LABELS = {
    "term_loan": "Term loan",
    "revolving_credit": "Revolving credit",
    "working_capital": "Working capital",
    "project_finance": "Project finance",
    "mortgage": "Mortgage",
    "vehicle_finance": "Vehicle finance",
    "bond": "Bond",
    "equity_investment": "Equity investment",
    "other_debt": "Other debt",
    "other": "Other",
}

FACILITY_STATUSES = ("pipeline", "committed", "active", "closed", "cancelled")
AMOUNT_KINDS = ("committed", "disbursed", "outstanding", "taxonomy_assessment")
